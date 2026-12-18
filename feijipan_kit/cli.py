"""命令行入口：``feijipan <命令>``。

设计原则：

* 每个命令都支持 ``--json``，输出结构与 MCP 工具一致，方便脚本复用；
* 失败一定带 ``error_code`` 与「下一步怎么办」，退出码区分类型（见 ``EXIT_*``）；
* 写操作有保护：``rm`` 需要 ``--yes``，只读模式（``FJP_READONLY=true``）直接拒绝。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from . import __version__
from .client import TYPE_FOLDER, FeijiClient
from .config import clear_auth
from .errors import FeijiError
from .transfer import Uploader, download_to

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_NOT_FOUND = 4
EXIT_CONFIRM = 5

_AUTH_CODES = {"FJP_AUTH_REQUIRED", "FJP_AUTH_EXPIRED"}
_NOT_FOUND_CODES = {"FJP_NOT_FOUND"}

EXAMPLES = """\
常用示例：
  feijipan login                      浏览器登录，自动保存 token
  feijipan status                     查看账号、容量、登录状态
  feijipan ls                         列出根目录
  feijipan ls /docs --json            列出目录并输出 JSON
  feijipan mkdir /docs/2026           创建多级目录
  feijipan upload ./a.zip --to /docs  上传（>4MB 自动分片）
  feijipan download /docs/a.zip --to .  下载到当前目录
  feijipan rename /docs/a.zip b.zip   重命名
  feijipan mv /docs/a.zip /archive    移动
  feijipan rm /docs/a.zip --yes       删除（进回收站）
  feijipan share /docs --days 7       创建 7 天有效的分享链接
  feijipan serve                     以 stdio 启动 MCP Server

退出码：0 成功 / 1 失败 / 2 参数错误 / 3 需要登录 / 4 未找到 / 5 需要确认
"""


# ---------------------------------------------------------------------- 输出


def _print_json(payload: Any) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n")


def _human_size(size: Any) -> str:
    try:
        value = float(size or 0)
    except (TypeError, ValueError):
        return "-"
    if value <= 0:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return "-"


def _ok(payload: dict[str, Any], as_json: bool, lines: list[str] | None = None) -> int:
    if as_json:
        _print_json({"ok": True, **payload})
    else:
        for line in lines or []:
            sys.stdout.write(line + "\n")
        if not lines:
            _print_json({"ok": True, **payload})
    return EXIT_OK


def _fail(exc: FeijiError, as_json: bool) -> int:
    if as_json:
        _print_json(exc.to_dict())
    else:
        sys.stderr.write(f"[{exc.error_code}] {exc.text}\n")
    if exc.error_code in _AUTH_CODES:
        return EXIT_AUTH
    if exc.error_code in _NOT_FOUND_CODES:
        return EXIT_NOT_FOUND
    return EXIT_ERROR


def _progress(label: str):
    state = {"last": 0.0}

    def report(done: int, total: int) -> None:
        now = time.time()
        if now - state["last"] < 0.1 and done != total:
            return
        state["last"] = now
        if total:
            sys.stderr.write(f"\r{label} {done * 100 // total}% ({_human_size(done)}/{_human_size(total)})")
        else:
            sys.stderr.write(f"\r{label} {_human_size(done)}")
        sys.stderr.flush()
        if done == total and total:
            sys.stderr.write("\n")

    return report


# ---------------------------------------------------------------------- 命令


def cmd_status(args: argparse.Namespace) -> int:
    client = FeijiClient()
    try:
        info = client.whoami()
        if info["logged_in"]:
            quota = client.quota()
            info.update({"used": quota["used"], "total": quota["total"]})
        if args.json:
            return _ok(info, True)
        lines = [
            f"账号：{info['account'] or '-'}（userId={info['userId'] or '-'}）",
            f"登录：{'已登录' if info['logged_in'] else '未登录（运行 feijipan login）'}",
            f"token：{info['token'] or '-'}",
            f"设备号：{info['uuid'] or '-'}",
            f"容量：已用 {info.get('used', '-')} / 总 {info.get('total', '-')}",
            f"数据目录：{info['data_dir']}",
            f"接口：{info['api_base']}",
            f"只读模式：{'是' if info['readonly'] else '否'}",
        ]
        return _ok(info, False, lines)
    finally:
        client.close()


def cmd_login(args: argparse.Namespace) -> int:
    from .auth import login

    def status(text: str) -> None:
        if not args.json:
            sys.stderr.write(text + "\n")

    result = login(timeout=args.timeout, channel=args.channel, headless=args.headless, on_status=status)
    return _ok(
        result,
        args.json,
        [f"登录成功：{result['account'] or result['userId']}", f"凭据已保存：{result['auth_path']}"],
    )


def cmd_logout(args: argparse.Namespace) -> int:
    removed = clear_auth()
    return _ok({"removed": removed}, args.json, ["已清除本地登录态" if removed else "本地没有登录态"])


def cmd_discover(args: argparse.Namespace) -> int:
    from .auth import discover

    def status(text: str) -> None:
        if not args.json:
            sys.stderr.write(text + "\n")

    result = discover(timeout=args.timeout, out_path=args.out, on_status=status)
    return _ok(
        result,
        args.json,
        [f"已记录 {result['requests']} 条请求 → {result['path']}", f"存储键：{', '.join(result['keys']) or '-'}"],
    )


def cmd_ls(args: argparse.Namespace) -> int:
    client = FeijiClient()
    try:
        target = (args.path or "").strip()
        if target.startswith("id:"):
            folder_id, items = target[3:], client.list_folder(target[3:], all_pages=True)
        else:
            try:
                folder_id = client.resolve_folder(target)
                items = client.list_folder(folder_id, all_pages=True)
            except FeijiError as exc:
                if exc.error_code not in ("FJP_NOT_A_FOLDER", "FJP_NOT_FOUND"):
                    raise
                item = client.resolve_entry(target)
                folder_id, items = "-", [item]
        if args.keyword:
            items = [item for item in items if args.keyword in item["name"]]
        payload = {"path": target or "/", "folder_id": folder_id, "count": len(items), "items": items}
        if args.json:
            return _ok(payload, True)
        lines = [f"# {target or '/'}（folderId={folder_id}）共 {len(items)} 项"]
        for item in items:
            kind = "DIR " if item["type"] == TYPE_FOLDER else "FILE"
            lines.append(
                f"{kind}  {_human_size(item['size']):>10}  {item.get('updated') or '-':<16}  "
                f"{item['id']:>12}  {item['name']}"
            )
        return _ok(payload, False, lines)
    finally:
        client.close()


def cmd_mkdir(args: argparse.Namespace) -> int:
    client = FeijiClient()
    try:
        result = client.mkdir_p(args.path)
        note = "已创建" if result["created"] else "已存在，直接复用"
        return _ok(result, args.json, [f"{note}：{result['name']}（folderId={result['id']}）"])
    finally:
        client.close()


def cmd_upload(args: argparse.Namespace) -> int:
    client = FeijiClient()
    try:
        if args.folder_id:
            # 允许 --folder-id 收到路径或 id:xxx：非法 folderId 会被服务端静默落到根目录。
            folder_id = client.resolve_folder(str(args.folder_id))
        elif args.mkdir:
            folder_id = client.mkdir_p(args.to)["id"]
        else:
            folder_id = client.resolve_folder(args.to)
        report = _progress("上传")
        results = []
        with Uploader(client) as uploader:
            for raw in args.paths:
                local = Path(raw).expanduser()
                name = args.name if args.name and len(args.paths) == 1 else None
                result = uploader.upload(local, folder_id, name=name, progress=report)
                results.append(result)
        payload = {"folder_id": folder_id, "uploaded": results}
        lines = [
            f"{item['name']} → {item['file_id']}（{item['mode']}，{_human_size(item['size'])}）"
            for item in results
        ]
        return _ok(payload, args.json, lines)
    finally:
        client.close()


def cmd_download(args: argparse.Namespace) -> int:
    client = FeijiClient()
    try:
        out_dir = Path(args.to).expanduser() if args.to else Path.cwd()
        out_dir.mkdir(parents=True, exist_ok=True)
        report = _progress("下载")
        results = []
        for target in args.targets:
            item = client.resolve_entry(target)
            if item["type"] == TYPE_FOLDER:
                raise FeijiError(
                    "FJP_IS_FOLDER",
                    f"{target} 是目录：下载前请先进入目录并指定文件。",
                    error_code="FJP_IS_FOLDER",
                )
            dest = out_dir / (item["name"] or f"{item['id']}.bin")
            results.append(download_to(client, item["id"], dest, progress=report))
        payload = {"downloaded": results}
        lines = [f"{item['path']}（{_human_size(item['size'])}）" for item in results]
        return _ok(payload, args.json, lines)
    finally:
        client.close()


def cmd_rename(args: argparse.Namespace) -> int:
    client = FeijiClient()
    try:
        item = client.resolve_entry(args.target)
        kind = item["type"]
        if kind == "unknown":
            kind = TYPE_FOLDER if args.dir else "file"
        result = client.rename(item["id"], args.new_name, is_dir=kind == TYPE_FOLDER)
        return _ok(result, args.json, [f"已重命名：{item['name'] or item['id']} → {args.new_name}"])
    finally:
        client.close()


def cmd_mv(args: argparse.Namespace) -> int:
    targets, dest = args.items[:-1], args.items[-1]
    client = FeijiClient()
    try:
        files, folders = [], []
        for target in targets:
            item = client.resolve_entry(target)
            (folders if item["type"] == TYPE_FOLDER else files).append(item["id"])
        dest_id = client.mkdir_p(dest)["id"]
        if files:
            client.move(files, dest_id, is_dir=False)
        if folders:
            client.move(folders, dest_id, is_dir=True)
        result = {"dest_id": dest_id, "moved_files": files, "moved_folders": folders}
        return _ok(result, args.json, [f"已移动 {len(files) + len(folders)} 项 → {dest}（folderId={dest_id}）"])
    finally:
        client.close()


def cmd_rm(args: argparse.Namespace) -> int:
    client = FeijiClient()
    try:
        files, folders = [], []
        for target in args.targets:
            item = client.resolve_entry(target)
            (folders if item["type"] == TYPE_FOLDER else files).append(item["id"])
        if not args.yes:
            if sys.stdin.isatty() and not args.json:
                answer = input(f"确认删除 {len(files) + len(folders)} 项（进回收站）？[y/N] ")
                if answer.strip().lower() not in ("y", "yes"):
                    sys.stderr.write("已取消。\n")
                    return EXIT_CONFIRM
            else:
                preview = {
                    "ok": False,
                    "dry_run": True,
                    "would_delete_files": files,
                    "would_delete_folders": folders,
                    "message": "这是预演结果；确认后请加 --yes 重新执行。",
                }
                if args.json:
                    _print_json(preview)
                else:
                    sys.stderr.write(f"需要确认：将删除 {len(files) + len(folders)} 项，请加 --yes。\n")
                return EXIT_CONFIRM
        if files:
            client.delete(files, is_dir=False)
        if folders:
            client.delete(folders, is_dir=True)
        result = {"deleted_files": files, "deleted_folders": folders}
        return _ok(result, args.json, [f"已删除 {len(files) + len(folders)} 项（可在回收站找回）"])
    finally:
        client.close()


def cmd_share(args: argparse.Namespace) -> int:
    client = FeijiClient()
    try:
        files, folders = [], []
        for target in args.targets:
            item = client.resolve_entry(target)
            (folders if item["type"] == TYPE_FOLDER else files).append(item["id"])
        result = client.share(file_ids=files, folder_ids=folders, days=args.days, code=args.code)
        url = result.get("share_url") or "（接口未返回链接，请用 feijipan discover 抓取字段）"
        lines = [f"分享链接：{url}", f"有效期：{'永久' if args.days == 0 else str(args.days) + ' 天'}"]
        if args.code:
            lines.append(f"提取码：{args.code}")
        return _ok(result, args.json, lines)
    finally:
        client.close()


def cmd_quota(args: argparse.Namespace) -> int:
    client = FeijiClient()
    try:
        result = client.quota()
        return _ok(result, args.json, [f"已用 {result['used']} / 总 {result['total']}"])
    finally:
        client.close()


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import main as server_main

    if not args.json:
        sys.stderr.write("feijipan-mcp 已启动（stdio），按 Ctrl+C 退出\n")
    server_main()
    return EXIT_OK


# ---------------------------------------------------------------------- 解析


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="feijipan",
        description="小飞机网盘（feijipan.com）命令行工具：上传/下载/列表/删除/重命名/分享",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--version", action="version", version=f"feijipan-kit {__version__}")
    parser.add_argument("--json", dest="json_top", action="store_true", help="以 JSON 输出（默认人类可读）")
    sub = parser.add_subparsers(dest="command", metavar="命令")

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        item = sub.add_parser(name, help=help_text, description=help_text, allow_abbrev=False)
        item.add_argument("--json", action="store_true", help="以 JSON 输出")
        return item

    p = add("login", "打开浏览器登录并自动保存 token")
    p.add_argument("--timeout", type=float, default=300.0, help="等待登录的秒数，默认 300")
    p.add_argument(
        "--channel",
        default="",
        help="浏览器通道：msedge / chrome / chromium，留空用 FJP_BROWSER_CHANNEL（默认 msedge）",
    )
    p.add_argument("--headless", action="store_true", help="无头模式（无法人工登录，仅供调试）")
    p.set_defaults(func=cmd_login)

    p = add("logout", "清除本地登录态")
    p.set_defaults(func=cmd_logout)

    p = add("status", "查看登录状态与容量")
    p.set_defaults(func=cmd_status)

    p = add("quota", "查看容量占用")
    p.set_defaults(func=cmd_quota)

    p = add("discover", "抓取网页端接口（校准字段，token 脱敏）")
    p.add_argument("--timeout", type=float, default=120.0, help="记录时长（秒），默认 120")
    p.add_argument("--out", default="", help="输出文件，默认 ~/.feijipan/discover.json")
    p.set_defaults(func=cmd_discover)

    p = add("ls", "列出目录内容")
    p.add_argument("path", nargs="?", default="", help="目录路径（/docs）或 id:xxx，留空为根目录")
    p.add_argument("--keyword", default="", help="按名称过滤")
    p.set_defaults(func=cmd_ls)

    p = add("mkdir", "创建目录（支持多级）")
    p.add_argument("path", help="目录路径，如 /docs/2026")
    p.set_defaults(func=cmd_mkdir)

    p = add("upload", "上传文件")
    p.add_argument("paths", nargs="+", help="本地文件路径（可多个）")
    p.add_argument("--to", default="0", help="网盘目录路径，默认根目录")
    p.add_argument("--folder-id", default="", help="直接指定 folderId，优先于 --to")
    p.add_argument("--name", default="", help="重命名（仅单文件时生效）")
    p.add_argument("--mkdir", action="store_true", help="目录不存在时自动创建")
    p.set_defaults(func=cmd_upload)

    p = add("download", "下载文件")
    p.add_argument("targets", nargs="+", help="网盘路径（/docs/a.zip）或 id:xxx")
    p.add_argument("--to", default="", help="本地目录，默认当前目录")
    p.set_defaults(func=cmd_download)

    p = add("rename", "重命名文件或目录")
    p.add_argument("target", help="路径或 id:xxx")
    p.add_argument("new_name", help="新名称")
    p.add_argument("--dir", action="store_true", help="target 为 id 时声明这是目录")
    p.set_defaults(func=cmd_rename)

    p = add("mv", "移动文件/目录")
    p.add_argument("items", nargs="+", metavar="目标... 目的目录", help="最后一个参数是目的目录")
    p.set_defaults(func=cmd_mv)

    p = add("rm", "删除文件/目录（进回收站）")
    p.add_argument("targets", nargs="+", help="路径或 id:xxx")
    p.add_argument("--yes", "-y", action="store_true", help="跳过确认")
    p.set_defaults(func=cmd_rm)

    p = add("share", "创建分享链接")
    p.add_argument("targets", nargs="+", help="路径或 id:xxx")
    p.add_argument("--days", type=int, default=7, help="有效期天数，0 为永久（默认 7）")
    p.add_argument("--code", default="", help="提取码，留空为公开链接")
    p.set_defaults(func=cmd_share)

    p = add("serve", "以 stdio 启动 MCP Server")
    p.set_defaults(func=cmd_serve)

    return parser


def _relax_stdio() -> None:
    """把 stdout/stderr 调到 UTF-8 + 容错。

    Windows 上管道默认是 cp936/cp1252，输出中文帮助或中文错误会直接
    ``UnicodeEncodeError`` 崩溃（CI 的 windows runner 即如此）；控制台输出走
    ``WriteConsoleW``，不受 encoding 影响，所以统一设 UTF-8 对两边都安全。
    非标准流（如测试的 capture 对象）没有 ``reconfigure``，忽略即可。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):  # pragma: no cover - 流已关闭
            pass


def main(argv: list[str] | None = None) -> int:
    _relax_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_USAGE
    args.json = bool(getattr(args, "json", False) or getattr(args, "json_top", False))
    try:
        return int(args.func(args))
    except FeijiError as exc:
        return _fail(exc, args.json)
    except KeyboardInterrupt:
        sys.stderr.write("\n已中断\n")
        return EXIT_ERROR
    except BrokenPipeError:  # pragma: no cover - 管道被关闭
        return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
