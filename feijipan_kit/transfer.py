"""文件传输层：七牛上传链路 + 直链下载。

上传分三步（与网页端一致）：

1. ``POST /app/7n/getUpToken`` 换上传凭证；返回 ``upToken == "-1"`` 表示
   服务端已存在同 md5 文件，直接秒传，``map.fileId`` 即结果；
2. 小文件（≤ 4MB）走七牛表单上传，大文件走「初始化分片 → 逐片 PUT → 合并」；
3. ``POST /ws/7n/results`` 拿回执，``status == 1`` 时才真正入库并返回 ``fileId``。

下载：``GET /ws/file/redirect`` 返回 302 到 CDN，跟随即可流式落盘。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import httpx

from .client import ssl_context
from .crypto import now_ms, sign_timestamp
from .errors import FeijiError

#: 分片大小，七牛要求 ≥ 4MB
CHUNK_SIZE = 4 * 1024 * 1024
#: 表单上传上限，超过走分片
FORM_LIMIT = 4 * 1024 * 1024
#: 分片并发数
CONCURRENCY = 5

Progress = Callable[[int, int], None]


def md5_of_file(path: Path) -> tuple[str, int]:
    """流式计算文件 md5 与字节数（大文件不占内存）。"""
    digest = hashlib.md5()
    size = 0
    with path.open("rb") as fh:
        while True:
            block = fh.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
            size += len(block)
    return digest.hexdigest(), size


def parse_up_token(token: str) -> dict[str, Any]:
    """解析七牛 upToken（``accessKey:sign:base64url(json)``），拿到 bucket 与 key。"""
    info: dict[str, Any] = {"bucket": "", "key": "", "deadline": 0}
    # 真实 token 是三段式（ak:sk:policy），policy 在最后一段
    body = token.split(":")[-1]
    padding = "=" * (-len(body) % 4)
    try:
        raw = base64.urlsafe_b64decode(body + padding)
        data = json.loads(raw)
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return info
    if not isinstance(data, dict):
        return info
    scope = str(data.get("scope") or "")
    if ":" in scope:
        bucket, key = scope.split(":", 1)
        info["bucket"] = bucket
        info["key"] = key
    else:
        info["bucket"] = scope
    try:
        info["deadline"] = int(data.get("deadline") or 0)
    except (TypeError, ValueError):
        info["deadline"] = 0
    return info


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii")


def _content_md5(data: bytes) -> str:
    return base64.b64encode(hashlib.md5(data).digest()).decode("ascii")


class Uploader:
    """把本地文件传到小飞机网盘，返回统一的结果字典。"""

    def __init__(
        self,
        client: Any,
        *,
        chunk_size: int = CHUNK_SIZE,
        concurrency: int = CONCURRENCY,
        timeout: float = 300.0,
        http: httpx.Client | None = None,
    ) -> None:
        self.client = client
        self.chunk_size = max(4 * 1024 * 1024, int(chunk_size))
        self.concurrency = max(1, int(concurrency))
        self.timeout = timeout
        self._owns_http = http is None
        self._http = http or httpx.Client(
            timeout=timeout, follow_redirects=True, verify=ssl_context(), trust_env=False
        )

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "Uploader":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------ 主流程

    def upload(
        self,
        local_path: str | Path,
        folder_id: str | int = "0",
        *,
        name: str | None = None,
        progress: Progress | None = None,
    ) -> dict[str, Any]:
        path = Path(local_path).expanduser()
        if not path.is_file():
            raise FeijiError(
                "FJP_FILE_MISSING",
                f"本地文件不存在：{path}",
                error_code="FJP_FILE_MISSING",
            )
        # 实测：folderId 传非法值时服务端不报错，文件会静默落到根目录。
        folder_id = str(folder_id).strip()
        if not folder_id.isdigit():
            raise FeijiError(
                "FJP_BAD_ARGUMENT",
                f"folder_id 必须是数字 id，收到 {folder_id!r}：请先用路径（如 --to /docs）解析出 id。",
                error_code="FJP_BAD_ARGUMENT",
            )
        self.client._ensure_writable()
        file_name = name or path.name
        md5, size = md5_of_file(path)
        ticket = self.client.get_up_token(
            file_name=file_name,
            file_size_kb=max(1, -(-size // 1024)),
            folder_id=folder_id,
            md5=md5,
            file_id="",
            type=1,
        )

        if ticket["instant"]:
            result = {
                "file_id": ticket["file_id"],
                "name": file_name,
                "size": size,
                "md5": md5,
                "folder_id": str(folder_id),
                "mode": "instant",
                "note": "服务端已存在相同 md5 文件，秒传成功",
            }
            if progress:
                progress(size, size)
            return result

        up_token = ticket["up_token"]
        parsed = parse_up_token(up_token)
        key = ticket.get("key") or parsed["key"] or self._default_key(file_name, size)

        if size <= FORM_LIMIT:
            self._form_upload(up_token, key, file_name, path)
            mode = "form"
        else:
            self._multipart_upload(up_token, key, file_name, path, size, progress)
            mode = "multipart"

        result = self._wait_result(
            up_token, folder_id=folder_id, file_name=file_name, size_bytes=size
        )
        result.update(
            {"name": file_name, "size": size, "md5": md5, "folder_id": str(folder_id), "mode": mode}
        )
        return result

    def _default_key(self, file_name: str, size: int) -> str:
        """upToken 里没有 key 时的兜底对象名（与网页端风格一致）。"""
        account = self.client.account or "anonymous"
        stamp = now_ms()
        safe = file_name.replace("/", "_")
        today = time.strftime("%Y/%m/%d")
        return f"disk/{today}/{account}/{stamp}_{size}_{safe}"

    # ------------------------------------------------------------------ 表单

    def _form_upload(self, up_token: str, key: str, file_name: str, path: Path) -> dict[str, Any]:
        domain = self.client.settings.upload_domain
        with path.open("rb") as fh:
            resp = self._http.post(
                f"{domain}/",
                data={"token": up_token, "key": key, "fname": file_name},
                files={"file": (file_name, fh, "application/octet-stream")},
            )
        data = self._json_or_error(resp, "七牛表单上传失败")
        return data

    # ------------------------------------------------------------------ 分片

    def _multipart_upload(
        self,
        up_token: str,
        key: str,
        file_name: str,
        path: Path,
        size: int,
        progress: Progress | None,
    ) -> dict[str, Any]:
        domain = self.client.settings.upload_domain
        bucket = self.client.settings.bucket
        base = f"{domain}/buckets/{bucket}/objects/{_b64url(key)}/uploads"
        headers = {"Authorization": f"UpToken {up_token}"}

        resp = self._http.post(base, headers=headers)
        init = self._json_or_error(resp, "分片初始化失败")
        upload_id = str(init.get("uploadId") or init.get("upload_id") or "")
        if not upload_id:
            raise FeijiError(
                "FJP_UPLOAD_INIT_FAILED",
                "分片初始化未返回 uploadId：可尝试用环境变量 FJP_UPLOAD_DOMAIN 指定其他区域域名。",
                payload=init,
                error_code="FJP_UPLOAD_INIT_FAILED",
            )

        part_size = self.chunk_size
        total_parts = -(-size // part_size)
        done = 0
        lock = __import__("threading").Lock()

        def put_part(part_number: int) -> dict[str, Any]:
            nonlocal done
            offset = (part_number - 1) * part_size
            with path.open("rb") as fh:
                fh.seek(offset)
                block = fh.read(part_size)
            part_headers = dict(headers)
            part_headers["Content-MD5"] = _content_md5(block)
            part_headers["Content-Type"] = "application/octet-stream"
            part_resp = self._http.put(
                f"{base}/{upload_id}/{part_number}", content=block, headers=part_headers
            )
            part_data = self._json_or_error(part_resp, f"第 {part_number} 片上传失败")
            etag = (
                part_resp.headers.get("etag")
                or part_resp.headers.get("ETag")
                or str(part_data.get("etag") or part_data.get("md5") or "")
            ).strip('"')
            if not etag:
                raise FeijiError(
                    "FJP_UPLOAD_PART_FAILED",
                    f"第 {part_number} 片未返回 etag。",
                    payload=part_data,
                    error_code="FJP_UPLOAD_PART_FAILED",
                )
            with lock:
                done += len(block)
                if progress:
                    progress(done, size)
            return {"partNumber": part_number, "etag": etag}

        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            parts = list(pool.map(put_part, range(1, total_parts + 1)))
        parts.sort(key=lambda item: item["partNumber"])

        resp = self._http.post(
            f"{base}/{upload_id}",
            headers={**headers, "Content-Type": "application/json"},
            json={"parts": parts, "fname": file_name},
        )
        return self._json_or_error(resp, "分片合并失败")

    # ------------------------------------------------------------------ 回执

    def _wait_result(
        self,
        up_token: str,
        *,
        folder_id: str | int,
        file_name: str,
        size_bytes: int = 0,
        attempts: int = 20,
    ) -> dict[str, Any]:
        """轮询 ``/ws/7n/results``；确认失败时退化为按文件名回查。

        实测（2026-12-18）：真实上传成功后该接口仍回 ``status: -1`` 且没有
        ``fileId``，``list[0].token`` 原样回显请求里的 token——它是旧客户端
        用的回执接口，网页端本身并不轮询它。因此这里只把 ``status == 1/200``
        当作硬确认，其余情况立刻走「按文件名回查」，避免每次上传白等。
        """
        _, signed_ts = sign_timestamp()
        last: Any = None
        for index in range(attempts):
            try:
                data = self.client.request(
                    "/ws/7n/results",
                    method="POST",
                    proved=True,
                    params={"tokenList": up_token, "tokenTime": signed_ts},
                )
            except FeijiError as exc:
                last = exc.to_dict()
                break
            items = data.get("list") or data.get("data") or []
            if isinstance(items, dict):
                items = [items]
            first = items[0] if isinstance(items, list) and items else {}
            if isinstance(first, dict):
                status = str(first.get("status", ""))
                if status in ("1", "200"):
                    file_id = str(
                        first.get("fileId") or first.get("id") or first.get("file_id") or ""
                    )
                    if file_id:
                        return {"file_id": file_id, "receipt": {"status": status}}
                if status not in ("0", "", "None"):
                    # 只留状态码：回执里的 token 是上传凭证，不该进日志/输出。
                    last = {"status": status}
                    break
            if index < attempts - 1:
                time.sleep(0.6)

        found = self.client.find(file_name, folder_id)
        files = [item for item in found if item["type"] == "file" and item["name"] == file_name]
        if files:
            # 同名文件可能不止一个（重复上传/秒传），先按大小收窄，再取最新。
            size_kb = max(1, -(-size_bytes // 1024)) if size_bytes else 0
            same_size = [item for item in files if size_kb and item.get("size_kb") == size_kb]
            newest = max(same_size or files, key=lambda item: str(item.get("updated") or ""))
            status = last.get("status") if isinstance(last, dict) else None
            return {
                "file_id": newest["id"],
                "raw": last,
                "note": f"回执未确认（status={status if status is not None else '-'}），已按文件名+大小回查",
            }
        raise FeijiError(
            "FJP_UPLOAD_UNCONFIRMED",
            f"上传已提交但服务端未确认入库：{file_name}。请稍后在网页端或 `feijipan ls` 复查。",
            payload=last,
            error_code="FJP_UPLOAD_UNCONFIRMED",
        )

    # ------------------------------------------------------------------ 工具

    @staticmethod
    def _json_or_error(resp: httpx.Response, message: str) -> dict[str, Any]:
        try:
            data = resp.json()
        except ValueError as exc:
            raise FeijiError(
                "FJP_UPLOAD_HTTP_ERROR",
                f"{message}（HTTP {resp.status_code}）：{resp.text[:200]}",
                http_status=resp.status_code,
                error_code="FJP_UPLOAD_HTTP_ERROR",
            ) from exc
        if resp.status_code >= 400 or (isinstance(data, dict) and data.get("error")):
            raise FeijiError(
                "FJP_UPLOAD_HTTP_ERROR",
                f"{message}（HTTP {resp.status_code}）：{json.dumps(data, ensure_ascii=False)[:300]}",
                http_status=resp.status_code,
                payload=data,
                error_code="FJP_UPLOAD_HTTP_ERROR",
            )
        return data if isinstance(data, dict) else {"raw": data}


def download_to(
    client: Any,
    file_id: str | int,
    dest: str | Path,
    *,
    progress: Progress | None = None,
    http: httpx.Client | None = None,
) -> dict[str, Any]:
    """按直链下载到 ``dest``（目录或文件路径）。"""
    url = client.download_url(file_id)
    target = Path(dest).expanduser()
    if target.is_dir() or str(dest).endswith(("/", os.sep)):
        target = target / str(file_id)

    target.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    owns = http is None
    stream_client = http or httpx.Client(
        timeout=600.0, follow_redirects=True, verify=ssl_context(), trust_env=False
    )
    try:
        with stream_client.stream(
            "GET", url, headers={"User-Agent": client._headers()["User-Agent"]}
        ) as resp:
            if resp.status_code >= 400:
                raise FeijiError(
                    "FJP_DOWNLOAD_FAILED",
                    f"下载失败（HTTP {resp.status_code}）：{url}",
                    http_status=resp.status_code,
                    error_code="FJP_DOWNLOAD_FAILED",
                )
            total = int(resp.headers.get("content-length") or 0)
            with target.open("wb") as fh:
                for block in resp.iter_bytes(1024 * 256):
                    fh.write(block)
                    written += len(block)
                    if progress:
                        progress(written, total)
    finally:
        if owns:
            stream_client.close()
    return {"file_id": str(file_id), "path": str(target), "size": written, "url": url}
