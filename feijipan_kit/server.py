"""MCP Server：把 CLI 能力暴露成 13 个工具。

约定：

* 所有工具返回 **JSON 字符串**（成功带 ``ok: true``，失败为 ``{"error": {...}}``），
  模型不需要解析人类可读文本；
* 阻塞操作（浏览器登录、上传、下载）放到线程里执行，避免卡住事件循环；
* stdout 只用于 MCP 协议，任何日志都不要打印（Playwright / httpx 也不例外）。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Callable

from mcp.server.fastmcp import FastMCP

from . import __version__
from .client import TYPE_FILE, TYPE_FOLDER, FeijiClient
from .config import clear_auth
from .errors import FeijiError
from .transfer import Uploader, download_to

mcp = FastMCP(
    "feijipan-mcp",
    instructions=(
        "小飞机网盘（feijipan.com）工具集。首次使用先调 fjp_login 打开浏览器登录；"
        "路径用 /a/b 形式，或 id:xxx 指定 id。删除必须先 confirm=true。"
    ),
)
# FastMCP 没有 version 参数，不设的话 initialize 会报 mcp 库自己的版本（如 1.30.0）。
mcp._mcp_server.version = __version__


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


async def _run(work: Callable[[], Any]) -> str:
    """把阻塞工作丢到线程执行，并把 FeijiError 转成结构化错误。"""
    try:
        return _json(await asyncio.to_thread(work))
    except FeijiError as exc:
        return _json(exc.to_dict())


def _folder_of(client: FeijiClient, path: str, folder_id: str) -> str:
    if folder_id:
        # 非法 folderId 服务端不会报错，文件会静默落到根目录，所以这里先解析成 id。
        return client.resolve_folder(str(folder_id))
    return client.resolve_folder(path or "0")


def _split_targets(client: FeijiClient, targets: list[str]) -> tuple[list[str], list[str], list[dict]]:
    files: list[str] = []
    folders: list[str] = []
    resolved: list[dict] = []
    for target in targets:
        item = client.resolve_entry(target)
        resolved.append(item)
        if item["type"] == TYPE_FOLDER:
            folders.append(item["id"])
        else:
            files.append(item["id"])
    return files, folders, resolved


# ---------------------------------------------------------------------- 状态


@mcp.tool()
async def fjp_status() -> str:
    """查看登录状态、账号与容量；未登录时提示下一步该做什么。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            info = client.whoami()
            if info["logged_in"]:
                try:
                    quota = client.quota()
                    info.update({"account": quota["account"] or info["account"], "used": quota["used"], "total": quota["total"]})
                except FeijiError as exc:
                    info["warning"] = exc.to_dict()["error"]
            return {"ok": True, **info}
        finally:
            client.close()

    return await _run(work)


@mcp.tool()
async def fjp_login(timeout: float = 300.0, channel: str = "") -> str:
    """打开本机浏览器完成登录并自动保存 token；channel 可填 msedge / chrome。"""

    def work() -> dict[str, Any]:
        from .auth import login

        return login(timeout=timeout, channel=channel or None, on_status=None)

    return await _run(work)


@mcp.tool()
async def fjp_logout() -> str:
    """清除本地保存的登录态（不会注销网页端会话）。"""

    def work() -> dict[str, Any]:
        return {"ok": True, "removed": clear_auth()}

    return await _run(work)


@mcp.tool()
async def fjp_quota() -> str:
    """查询已用/总容量。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            return {"ok": True, **client.quota()}
        finally:
            client.close()

    return await _run(work)


# ---------------------------------------------------------------------- 目录


@mcp.tool()
async def fjp_list(path: str = "", folder_id: str = "", keyword: str = "", all_pages: bool = True) -> str:
    """列出目录内容。path 形如 /docs，空为根目录；keyword 按名称过滤。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            fid = _folder_of(client, path, folder_id)
            items = client.list_folder(fid, all_pages=all_pages)
            if keyword:
                items = [item for item in items if keyword in item["name"]]
            return {"ok": True, "folder_id": fid, "count": len(items), "items": items}
        finally:
            client.close()

    return await _run(work)


@mcp.tool()
async def fjp_mkdir(path: str) -> str:
    """创建目录，支持多级（/a/b/c），已存在则复用。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            return {"ok": True, **client.mkdir_p(path)}
        finally:
            client.close()

    return await _run(work)


@mcp.tool()
async def fjp_rename(target: str, new_name: str, is_dir: bool = False) -> str:
    """重命名文件或目录；target 用路径或 id:xxx，id 形式需指明 is_dir。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            item = client.resolve_entry(target)
            kind = item["type"]
            if kind == "unknown":
                kind = TYPE_FOLDER if is_dir else TYPE_FILE
            result = client.rename(item["id"], new_name, is_dir=kind == TYPE_FOLDER)
            return {"ok": True, **result}
        finally:
            client.close()

    return await _run(work)


@mcp.tool()
async def fjp_move(targets: list[str], dest: str) -> str:
    """把文件/目录移动到 dest（目录路径，不存在会自动创建）。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            files, folders, _ = _split_targets(client, targets)
            dest_id = client.mkdir_p(dest)["id"]
            result: dict[str, Any] = {"moved_files": files, "moved_folders": folders, "dest_id": dest_id}
            if files:
                client.move(files, dest_id, is_dir=False)
            if folders:
                client.move(folders, dest_id, is_dir=True)
            return {"ok": True, **result}
        finally:
            client.close()

    return await _run(work)


@mcp.tool()
async def fjp_delete(targets: list[str], confirm: bool = False) -> str:
    """删除文件/目录（进回收站）。必须显式传 confirm=true 才会执行。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            if not confirm:
                files, folders, _ = _split_targets(client, targets)
                return {
                    "ok": False,
                    "dry_run": True,
                    "would_delete_files": files,
                    "would_delete_folders": folders,
                    "message": "这是预演结果；确认后请重新调用并传 confirm=true。",
                }
            files, folders, _ = _split_targets(client, targets)
            if files:
                client.delete(files, is_dir=False)
            if folders:
                client.delete(folders, is_dir=True)
            return {"ok": True, "deleted_files": files, "deleted_folders": folders}
        finally:
            client.close()

    return await _run(work)


# ---------------------------------------------------------------------- 传输


@mcp.tool()
async def fjp_upload(local_path: str, path: str = "", folder_id: str = "", name: str = "") -> str:
    """上传本地文件到网盘目录（path 为空则根目录）；大于 4MB 自动分片。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            fid = _folder_of(client, path, folder_id)
            with Uploader(client) as uploader:
                result = uploader.upload(local_path, fid, name=name or None)
            return {"ok": True, **result}
        finally:
            client.close()

    return await _run(work)


@mcp.tool()
async def fjp_download(target: str = "", file_id: str = "", out_dir: str = "") -> str:
    """下载文件到本地：target 用路径（/docs/a.zip）或 id:xxx；out_dir 为空则当前目录。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            fid = file_id
            name = ""
            if not fid:
                item = client.resolve_entry(target)
                if item["type"] == TYPE_FOLDER:
                    raise FeijiError(
                        "FJP_IS_FOLDER",
                        "目标是目录：请指定目录内的具体文件。",
                        error_code="FJP_IS_FOLDER",
                    )
                fid, name = item["id"], item["name"]
            dest = out_dir or "."
            if name:
                dest = str(Path(dest) / name)
            return {"ok": True, **download_to(client, fid, dest)}
        finally:
            client.close()

    return await _run(work)


@mcp.tool()
async def fjp_share(targets: list[str], days: int = 7, code: str = "") -> str:
    """创建分享链接；days=0 表示永久，code 为提取码（留空则公开）。"""

    def work() -> dict[str, Any]:
        client = FeijiClient()
        try:
            files, folders, _ = _split_targets(client, targets)
            result = client.share(file_ids=files, folder_ids=folders, days=days, code=code)
            return {"ok": True, **result}
        finally:
            client.close()

    return await _run(work)


@mcp.tool()
async def fjp_discover(timeout: float = 120.0, out: str = "") -> str:
    """抓取网页端真实请求，用于校准分享/上传等接口字段（token 已脱敏）。"""

    def work() -> dict[str, Any]:
        from .auth import discover

        return discover(timeout=timeout, out_path=out or None, on_status=None)

    return await _run(work)


def main() -> None:
    """stdio 入口，供 MCP 客户端调用。"""
    mcp.run()


if __name__ == "__main__":  # pragma: no cover
    main()
