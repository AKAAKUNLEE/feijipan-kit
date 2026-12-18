"""CLI 测试：退出码、JSON 输出、确认保护、参数优先级。"""

from __future__ import annotations

import json
from typing import Any, Callable

import httpx
import pytest

import feijipan_kit.cli as cli
from feijipan_kit.client import FeijiClient
from feijipan_kit.config import Settings


def ok(**kwargs: Any) -> httpx.Response:
    return httpx.Response(200, json={"code": 200, **kwargs})


def install(monkeypatch, handler: Callable[[httpx.Request], httpx.Response]) -> FeijiClient:
    settings = Settings.load()
    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = FeijiClient(
        auth={"uuid": "dev", "appToken": "tok", "userId": "42", "account": "demo@example.com"},
        settings=settings,
        http=http,
    )
    monkeypatch.setattr(cli, "FeijiClient", lambda *a, **kw: client)
    return client


def test_no_command_prints_help(capsys) -> None:
    assert cli.main([]) == cli.EXIT_USAGE
    assert "小飞机网盘" in capsys.readouterr().out


def test_version_flag() -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["--version"])
    assert caught.value.code == 0


def test_relax_stdio_sets_utf8(monkeypatch) -> None:
    """Windows 管道默认 GBK/cp1252，必须显式切到 UTF-8 才能输出中文。"""
    seen: list[dict[str, Any]] = []

    class Fake:
        def reconfigure(self, **kwargs: Any) -> None:
            seen.append(kwargs)

    monkeypatch.setattr(cli.sys, "stdout", Fake())
    monkeypatch.setattr(cli.sys, "stderr", Fake())
    cli._relax_stdio()
    assert seen == [{"encoding": "utf-8", "errors": "replace"}] * 2


def test_relax_stdio_tolerates_plain_stream(monkeypatch) -> None:
    class Plain:
        pass

    monkeypatch.setattr(cli.sys, "stdout", Plain())
    monkeypatch.setattr(cli.sys, "stderr", Plain())
    cli._relax_stdio()  # 不应抛异常


def test_status_not_logged_in(capsys) -> None:
    assert cli.main(["status", "--json"]) == cli.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["logged_in"] is False


def test_global_json_flag_before_command(capsys) -> None:
    assert cli.main(["--json", "status"]) == cli.EXIT_OK
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_status_human_output(capsys) -> None:
    assert cli.main(["status"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "未登录" in out and "容量" in out


def test_ls_json(monkeypatch, capsys) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return ok(totalPage=1, list=[{"fileId": "1", "fileName": "a.zip", "fileSize": 2048}])

    install(monkeypatch, handler)
    assert cli.main(["ls", "--json"]) == cli.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["items"][0]["size"] == 2048 * 1024


def test_ls_human_table(monkeypatch, capsys) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return ok(totalPage=1, list=[{"fileType": 2, "folderId": "3", "folderName": "docs"}])

    install(monkeypatch, handler)
    assert cli.main(["ls"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "DIR" in out and "docs" in out


def test_ls_not_found_exit_code(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": 404, "msg": "目录不存在"})

    install(monkeypatch, handler)
    assert cli.main(["ls", "/nope"]) == cli.EXIT_NOT_FOUND


def test_auth_error_exit_code(monkeypatch, capsys) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"code": -2, "msg": "登录失效"})

    install(monkeypatch, handler)
    assert cli.main(["ls", "--json"]) == cli.EXIT_AUTH
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["error_code"] == "FJP_AUTH_EXPIRED"


def test_mkdir(monkeypatch, capsys) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/record/file/list":
            return ok(totalPage=1, list=[])
        return ok(list=[{"id": "55"}])

    install(monkeypatch, handler)
    assert cli.main(["mkdir", "/new", "--json"]) == cli.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["id"] == "55"
    assert payload["created"] is True


def test_rm_requires_confirmation(monkeypatch, capsys) -> None:
    called: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(request.url.path)
        if request.url.path == "/app/record/file/list":
            return ok(totalPage=1, list=[{"fileId": "5", "fileName": "a.txt", "fileSize": 10}])
        return ok()

    install(monkeypatch, handler)
    assert cli.main(["rm", "id:5", "--json"]) == cli.EXIT_CONFIRM
    payload = json.loads(capsys.readouterr().out)
    assert payload["dry_run"] is True
    assert payload["would_delete_files"] == ["5"]
    # 预演只做类型探测，不落删除请求
    assert called == ["/app/record/file/list"]


def test_rm_with_yes(monkeypatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/record/file/list":
            return ok(totalPage=1, list=[{"fileId": "5", "fileName": "a.txt", "fileSize": 10}])
        bodies.append(json.loads(request.content))
        return ok()

    install(monkeypatch, handler)
    assert cli.main(["rm", "id:5", "--yes"]) == cli.EXIT_OK
    assert bodies == [{"fileIds": "5", "folderIds": "", "status": 0}]


def test_rm_folder_by_id(monkeypatch) -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/record/file/list":
            # 目录在按 id 探测时回空列表
            return ok(totalPage=0, list=[])
        bodies.append(json.loads(request.content))
        return ok()

    install(monkeypatch, handler)
    assert cli.main(["rm", "id:2180414716", "--yes"]) == cli.EXIT_OK
    assert bodies == [{"fileIds": "", "folderIds": "2180414716", "status": 0}]


def test_share_prints_url(monkeypatch, capsys) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return ok(map={"shareUrl": "https://www.feijipan.com/s/xyz"})

    install(monkeypatch, handler)
    assert cli.main(["share", "id:5", "--days", "3"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    assert "https://www.feijipan.com/s/xyz" in out
    assert "3 天" in out


def test_upload_missing_file(monkeypatch) -> None:
    install(monkeypatch, lambda request: ok())
    assert cli.main(["upload", "definitely-missing.bin", "--folder-id", "0"]) == cli.EXIT_ERROR


def test_upload_with_folder_id_skips_path_lookup(monkeypatch, tmp_path) -> None:
    local = tmp_path / "a.bin"
    local.write_bytes(b"abc")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/7n/getUpToken":
            return ok(map={"upToken": "-1", "fileId": "900"})
        return ok()

    install(monkeypatch, handler)
    assert cli.main(["upload", str(local), "--folder-id", "7", "--json"]) == cli.EXIT_OK


def test_upload_folder_id_accepts_path(monkeypatch, capsys, tmp_path) -> None:
    """--folder-id 收到路径时先解析成数字 id：非法 folderId 会被服务端静默落到根目录。"""
    local = tmp_path / "a.bin"
    local.write_bytes(b"abc")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/app/record/file/list":
            assert request.url.params["folderId"] == "0"
            return ok(totalPage=1, list=[{"fileType": 2, "folderId": "77", "folderName": "docs"}])
        if request.url.path == "/app/7n/getUpToken":
            return ok(map={"upToken": "-1", "fileId": "900"})
        return ok()

    install(monkeypatch, handler)
    assert cli.main(["upload", str(local), "--folder-id", "/docs", "--json"]) == cli.EXIT_OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["folder_id"] == "77"


def test_upload_rejects_bad_folder_id(monkeypatch, tmp_path) -> None:
    local = tmp_path / "a.bin"
    local.write_bytes(b"abc")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"code": 404})

    install(monkeypatch, handler)
    assert cli.main(["upload", str(local), "--folder-id", "nope", "--json"]) == cli.EXIT_NOT_FOUND


def test_parser_rejects_abbreviated_flag(monkeypatch) -> None:
    # 以前 `--folder` 会被前缀匹配成 --folder-id，把路径当 id 静默传到根目录。
    install(monkeypatch, lambda r: ok())
    with pytest.raises(SystemExit) as caught:
        cli.main(["upload", "x.bin", "--folder", "/docs"])
    assert caught.value.code == 2


def test_parser_help_lists_all_commands() -> None:
    text = cli.build_parser().format_help()
    for command in ("login", "ls", "upload", "download", "rename", "mv", "rm", "share", "serve"):
        assert command in text
