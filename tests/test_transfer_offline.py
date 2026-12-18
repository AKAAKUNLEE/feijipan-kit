"""上传/下载离线测试：秒传、表单、分片、回执兜底、直链落盘。"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest

from feijipan_kit import transfer
from feijipan_kit.errors import FeijiError
from feijipan_kit.transfer import Uploader, download_to, md5_of_file, parse_up_token


def uptoken(key: str = "disk/a.bin", bucket: str = "wpanstore") -> str:
    body = base64.urlsafe_b64encode(
        json.dumps({"scope": f"{bucket}:{key}", "deadline": 1800000000}).encode()
    ).decode()
    return f"testak:testsk:{body}"


def ok(**kwargs: Any) -> httpx.Response:
    return httpx.Response(200, json={"code": 200, **kwargs})


def mock(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_md5_of_file(tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"hello")
    digest, size = md5_of_file(path)
    assert size == 5
    assert digest == "5d41402abc4b2a76b9719d911017c592"


def test_parse_up_token() -> None:
    parsed = parse_up_token(uptoken("disk/x/y.bin"))
    assert parsed["bucket"] == "wpanstore"
    assert parsed["key"] == "disk/x/y.bin"
    assert parsed["deadline"] == 1800000000
    assert parse_up_token("garbage")["key"] == ""


def test_upload_instant(client_factory, tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"x" * 10)
    client = client_factory(lambda r: ok(map={"upToken": "-1", "fileId": "777"}))
    with Uploader(client, http=mock(lambda r: ok())) as uploader:
        result = uploader.upload(path)
    assert result["file_id"] == "777"
    assert result["mode"] == "instant"
    assert result["size"] == 10


def test_upload_form(client_factory, tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"y" * 100)
    token = uptoken()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path_ = request.url.path
        if path_ == "/app/7n/getUpToken":
            body = json.loads(request.content)
            assert body["fileSize"] == 1  # KB 向上取整
            assert body["type"] == 1
            return ok(map={"upToken": token, "fileId": ""})
        if request.url.host == "upload.test":
            assert b'name="token"' in request.content
            assert b'name="fname"' in request.content
            return httpx.Response(200, json={"key": "disk/a.bin", "hash": "Fabc"})
        if path_ == "/ws/7n/results":
            return ok(list=[{"status": 1, "fileId": "501"}])
        return httpx.Response(404, json={"code": 404})

    client = client_factory(handler)
    with Uploader(client, http=mock(handler)) as uploader:
        result = uploader.upload(path, "12", name="renamed.bin")
    assert result["file_id"] == "501"
    assert result["mode"] == "form"
    assert result["name"] == "renamed.bin"
    assert result["folder_id"] == "12"
    assert any(item.url.host == "upload.test" for item in seen)


def test_upload_multipart(client_factory, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(transfer, "FORM_LIMIT", 4)
    path = tmp_path / "big.bin"
    path.write_bytes(b"z" * 20)
    token = uptoken("disk/big.bin")
    parts: list[dict[str, Any]] = []
    completion: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path_ = request.url.path
        if path_ == "/app/7n/getUpToken":
            return ok(map={"upToken": token, "fileId": ""})
        if path_.endswith("/uploads") and request.method == "POST":
            return ok(uploadId="up1")
        if "/uploads/up1/" in path_ and request.method == "PUT":
            assert request.headers["content-md5"]
            number = int(path_.rsplit("/", 1)[-1])
            parts.append({"number": number, "len": len(request.content)})
            return ok(etag=f"e{number}")
        if path_.endswith("/uploads/up1") and request.method == "POST":
            completion.update(json.loads(request.content))
            return ok(key="disk/big.bin")
        if path_ == "/ws/7n/results":
            return ok(list=[{"status": 1, "fileId": "601"}])
        return httpx.Response(404, json={"code": 404})

    client = client_factory(handler)
    with Uploader(client, chunk_size=8, concurrency=2, http=mock(handler)) as uploader:
        uploader.chunk_size = 8
        result = uploader.upload(path)
    assert result["file_id"] == "601"
    assert result["mode"] == "multipart"
    assert sorted(item["number"] for item in parts) == [1, 2, 3]
    assert [item["partNumber"] for item in completion["parts"]] == [1, 2, 3]
    assert completion["fname"] == "big.bin"


def test_upload_results_fallback_to_name(client_factory, tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"q" * 10)

    def handler(request: httpx.Request) -> httpx.Response:
        path_ = request.url.path
        if path_ == "/app/7n/getUpToken":
            return ok(map={"upToken": uptoken(), "fileId": ""})
        if request.url.host == "upload.test":
            return httpx.Response(200, json={"key": "k"})
        if path_ == "/ws/7n/results":
            return httpx.Response(200, json={"code": 500, "msg": "回执失败"})
        if path_ == "/app/record/file/list":
            return ok(totalPage=1, list=[{"fileId": "801", "fileName": "a.bin", "fileSize": 1}])
        return httpx.Response(404, json={"code": 404})

    client = client_factory(handler)
    with Uploader(client, http=mock(handler)) as uploader:
        result = uploader.upload(path)
    assert result["file_id"] == "801"
    assert "回查" in result["note"]


def test_upload_results_status_minus_one_falls_back(client_factory, tmp_path: Path) -> None:
    """真实回执：status=-1 且 token 原样回显、无 fileId → 立刻回查且不泄露 token。"""
    path = tmp_path / "a.bin"
    path.write_bytes(b"w" * 2048)
    token = uptoken()
    result_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path_ = request.url.path
        if path_ == "/app/7n/getUpToken":
            return ok(map={"upToken": token, "fileId": ""})
        if request.url.host == "upload.test":
            return httpx.Response(200, json={"key": "k"})
        if path_ == "/ws/7n/results":
            result_calls["n"] += 1
            return ok(list=[{"status": -1, "token": token}])
        if path_ == "/app/record/file/list":
            return ok(totalPage=1, list=[{"fileId": "901", "fileName": "a.bin", "fileSize": 2}])
        return httpx.Response(404, json={"code": 404})

    client = client_factory(handler)
    with Uploader(client, http=mock(handler)) as uploader:
        result = uploader.upload(path)
    assert result["file_id"] == "901"
    assert result_calls["n"] == 1  # status=-1 直接回查，不空转
    assert "status=-1" in result["note"]
    assert token not in json.dumps(result, ensure_ascii=False)


def test_upload_missing_local_file(client_factory, tmp_path: Path) -> None:
    client = client_factory(lambda r: ok())
    with Uploader(client, http=mock(lambda r: ok())) as uploader:
        with pytest.raises(FeijiError) as caught:
            uploader.upload(tmp_path / "nope.bin")
    assert caught.value.error_code == "FJP_FILE_MISSING"


def test_upload_rejects_non_numeric_folder_id(client_factory, tmp_path: Path) -> None:
    """服务端对非法 folderId 不报错而是落到根目录，所以本地必须拦住。"""
    path = tmp_path / "a.bin"
    path.write_bytes(b"x")
    client = client_factory(lambda r: ok())
    with Uploader(client, http=mock(lambda r: ok())) as uploader:
        with pytest.raises(FeijiError) as caught:
            uploader.upload(path, "/docs")
    assert caught.value.error_code == "FJP_BAD_ARGUMENT"


def test_upload_form_http_error(client_factory, tmp_path: Path) -> None:
    path = tmp_path / "a.bin"
    path.write_bytes(b"q")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/7n/getUpToken":
            return ok(map={"upToken": uptoken(), "fileId": ""})
        return httpx.Response(401, json={"error": "bad token"})

    client = client_factory(handler)
    with Uploader(client, http=mock(handler)) as uploader:
        with pytest.raises(FeijiError) as caught:
            uploader.upload(path)
    assert caught.value.error_code == "FJP_UPLOAD_HTTP_ERROR"


def test_download_to(client_factory, tmp_path: Path) -> None:
    payload = b"downloaded-bytes"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ws/file/redirect":
            return httpx.Response(302, headers={"location": "https://cdn.test/f.bin"})
        return httpx.Response(200, content=payload, headers={"content-length": str(len(payload))})

    client = client_factory(handler)
    seen: list[tuple[int, int]] = []
    result = download_to(
        client, "9", tmp_path / "out.bin", progress=lambda d, t: seen.append((d, t)), http=mock(handler)
    )
    assert Path(result["path"]).read_bytes() == payload
    assert result["size"] == len(payload)
    assert seen[-1] == (len(payload), len(payload))


def test_download_to_dir_uses_file_id(client_factory, tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/ws/file/redirect":
            return httpx.Response(302, headers={"location": "https://cdn.test/f.bin"})
        return httpx.Response(200, content=b"abc")

    client = client_factory(handler)
    result = download_to(client, "42", tmp_path, http=mock(handler))
    assert Path(result["path"]) == tmp_path / "42"
