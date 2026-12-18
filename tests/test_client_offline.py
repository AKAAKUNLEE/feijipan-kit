"""HTTP 客户端离线测试：翻页、错误映射、token 失效重登、请求体、路径解析。"""

from __future__ import annotations

import json
from typing import Callable

import httpx
import pytest

from feijipan_kit.client import FeijiClient, extract_share_url, normalize_item
from feijipan_kit.errors import FeijiError

Route = Callable[[httpx.Request], httpx.Response]


def router(routes: dict[str, Route]) -> Route:
    def handler(request: httpx.Request) -> httpx.Response:
        route = routes.get(request.url.path)
        if route is None:
            return httpx.Response(404, json={"code": 404, "msg": f"no route {request.url.path}"})
        return route(request)

    return handler


def ok(**kwargs) -> httpx.Response:
    return httpx.Response(200, json={"code": 200, **kwargs})


# ---------------------------------------------------------------------- 基础


def test_common_params(client_factory) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok(map={"userId": "42", "account": "demo@example.com", "usedSize": "1 GB", "totalSize": "10 GB"})

    client = client_factory(router({"/app/user/account/map": handler}))
    info = client.user_info()
    assert info["account"] == "demo@example.com"

    query = seen[0].url.params
    assert query["uuid"] == "dev-0001"
    assert query["devCode"] == "dev-0001"
    assert query["devType"] == "6"
    assert query["devModel"] == "chrome"
    assert query["extra"] == "2"
    assert len(query["timestamp"]) == 32
    assert query["appToken"] == "token-abcdef"
    assert seen[0].headers["referer"] == "https://www.feijipan.com/"


def test_list_paging_and_size_unit(client_factory) -> None:
    pages = {
        1: [
            {"fileType": 2, "folderId": "11", "folderName": "docs"},
            {"fileType": 1, "fileId": "12", "fileName": "a.zip", "fileSize": 1024, "updTime": "2026-01-01"},
        ],
        2: [{"fileType": 1, "fileId": "13", "fileName": "b.bin", "fileSize": 2}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"])
        return ok(totalPage=2, list=pages[offset])

    client = client_factory(router({"/app/record/file/list": handler}))
    items = client.list_folder("0", all_pages=True)
    assert [item["name"] for item in items] == ["docs", "a.zip", "b.bin"]
    assert items[0]["type"] == "folder"
    assert items[1]["size"] == 1024 * 1024
    assert items[1]["size_kb"] == 1024
    assert items[2]["size"] == 2048


def test_list_single_page_when_all_pages_false(client_factory) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(int(request.url.params["offset"]))
        return ok(totalPage=5, list=[{"fileId": "1", "fileName": "x", "fileSize": 0}])

    client = client_factory(router({"/app/record/file/list": handler}))
    assert len(client.list_folder("0")) == 1
    assert calls == [1]


# ---------------------------------------------------------------------- 错误


def test_error_mapping_404(client_factory) -> None:
    client = client_factory(router({"/app/file/folder/save": lambda r: httpx.Response(200, json={"code": 404, "msg": "不存在"})}))
    with pytest.raises(FeijiError) as caught:
        client.create_folder("0", "x")
    assert caught.value.error_code == "FJP_NOT_FOUND"
    assert caught.value.to_dict()["error"]["message"] == "不存在"


def test_error_retryable_minus_one(client_factory) -> None:
    client = client_factory(router({"/app/file/delete": lambda r: httpx.Response(200, json={"code": -1, "msg": "稍后重试"})}), auth={"uuid": "d", "appToken": "t"})
    with pytest.raises(FeijiError) as caught:
        client.delete(["1"], is_dir=False)
    assert caught.value.retryable is True
    assert caught.value.error_code == "FJP_UPSTREAM_ERROR"


def test_token_expired_without_password(client_factory) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"code": -2, "msg": "登录失效"})

    client = client_factory(router({"/app/record/file/list": handler}), auth={"uuid": "d", "appToken": "t"})
    with pytest.raises(FeijiError) as caught:
        client.list_folder("0")
    assert caught.value.error_code == "FJP_AUTH_EXPIRED"
    assert calls == ["/app/record/file/list"]


def test_token_expired_auto_relogin(client_factory) -> None:
    map_calls = {"n": 0}

    def map_handler(request: httpx.Request) -> httpx.Response:
        map_calls["n"] += 1
        if map_calls["n"] == 1:
            return httpx.Response(200, json={"code": -2, "msg": "登录失效"})
        return ok(map={"userId": "42", "account": "demo@example.com"})

    def login_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body == {"loginName": "u", "loginPwd": "p"}
        return ok(data={"appToken": "token-new"})

    client = client_factory(
        router({"/app/user/account/map": map_handler, "/ws/login": login_handler}),
        auth={"uuid": "d", "appToken": "old", "username": "u", "password": "p"},
    )
    info = client.user_info()
    assert info["userId"] == "42"
    assert client.token == "token-new"
    # 1 次原始请求（-2）+ 重登时校验账号 + 重试原始请求
    assert map_calls["n"] == 3
    assert client.auth["appToken"] == "token-new"


def test_network_error_retries_then_raises(client_factory, monkeypatch) -> None:
    monkeypatch.setattr("feijipan_kit.client.time.sleep", lambda *_args: None)
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        raise httpx.ConnectError("boom", request=request)

    client = client_factory(router({"/app/user/account/map": handler}))
    client.settings.retries = 2
    with pytest.raises(FeijiError) as caught:
        client.user_info()
    assert caught.value.error_code == "FJP_NETWORK_ERROR"
    assert caught.value.retryable is True
    assert attempts["n"] == 3


def test_network_error_recovers_on_retry(client_factory, monkeypatch) -> None:
    monkeypatch.setattr("feijipan_kit.client.time.sleep", lambda *_args: None)
    attempts = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ReadTimeout("slow", request=request)
        return ok(map={"userId": "42", "account": "demo@example.com"})

    client = client_factory(router({"/app/user/account/map": handler}))
    client.settings.retries = 1
    assert client.user_info()["userId"] == "42"
    assert attempts["n"] == 2


def test_missing_token_raises_auth_required(client_factory) -> None:
    client = client_factory(router({}), auth={"uuid": "d"})
    with pytest.raises(FeijiError) as caught:
        client.list_folder("0")
    assert caught.value.error_code == "FJP_AUTH_REQUIRED"


def test_readonly_blocks_writes(client_factory) -> None:
    client = client_factory(router({}))
    client.settings.readonly = True
    with pytest.raises(FeijiError) as caught:
        client.create_folder("0", "x")
    assert caught.value.error_code == "FJP_READONLY"


# ---------------------------------------------------------------------- 请求体


def test_create_folder_body(client_factory) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return ok(list=[{"id": "88", "folderName": "new"}])

    client = client_factory(router({"/app/file/folder/save": handler}))
    result = client.create_folder("0", "new", "备注")
    assert result == {"id": "88", "name": "new", "parent_id": "0"}
    assert captured == {"folderId": "0", "folderName": "new", "folderDesc": "备注"}


def test_rename_and_move_bodies(client_factory) -> None:
    bodies: list[dict[str, object]] = []

    def capture(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return ok()

    client = client_factory(
        router({"/app/file/edit": capture, "/app/file/folder/edit": capture, "/app/file/folder/move": capture})
    )
    client.rename("5", "b.zip", is_dir=False)
    client.rename("6", "docs2", is_dir=True)
    client.move(["5"], "9", is_dir=False)
    client.move(["6"], "9", is_dir=True)
    assert bodies[0] == {"fileId": "5", "fileName": "b.zip", "fileDesc": ""}
    assert bodies[1] == {"folderId": "6", "folderName": "docs2", "folderDesc": ""}
    assert bodies[2] == {"fileIds": "5", "folderIds": "", "targetId": "9"}
    assert bodies[3] == {"fileIds": "", "folderIds": "6", "targetId": "9"}


def test_delete_body(client_factory) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return ok()

    client = client_factory(router({"/app/file/delete": handler}))
    client.delete(["1", "2"], is_dir=False)
    assert captured == {"fileIds": "1,2", "folderIds": "", "status": 0}


def test_share_payload_and_url(client_factory) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return ok(map={"shareUrl": "https://www.feijipan.com/s/abcd", "code": "x1"})

    client = client_factory(router({"/app/share/url": handler}))
    result = client.share(file_ids=["7"], days=7, code="")
    assert result["share_url"] == "https://www.feijipan.com/s/abcd"
    assert captured["fileIds"] == "7"
    assert captured["folderIds"] == ""
    assert captured["term"] == 7
    assert captured["showRecommend"] == 0


def test_share_requires_target(client_factory) -> None:
    client = client_factory(router({}))
    with pytest.raises(FeijiError) as caught:
        client.share()
    assert caught.value.error_code == "FJP_BAD_ARGUMENT"


def test_extract_share_url_nested() -> None:
    payload = {"data": {"list": [{"info": {"link": "https://x.test/s/1"}}]}}
    assert extract_share_url(payload) == "https://x.test/s/1"
    assert extract_share_url({"a": 1}) == ""
    assert extract_share_url("https://x.test/s/2") == "https://x.test/s/2"


# ---------------------------------------------------------------------- 上传凭证 / 下载


def test_get_up_token_normal_and_instant(client_factory) -> None:
    responses = iter(
        [
            ok(map={"upToken": "abc:def", "fileId": ""}),
            ok(map={"upToken": "-1", "fileId": "999"}),
        ]
    )
    client = client_factory(router({"/app/7n/getUpToken": lambda r: next(responses)}))
    first = client.get_up_token(file_name="a.bin", file_size_kb=3, md5="m")
    assert first["instant"] is False
    assert first["up_token"] == "abc:def"

    second = client.get_up_token(file_name="a.bin", file_size_kb=3, md5="m")
    assert second["instant"] is True
    assert second["file_id"] == "999"


def test_get_up_token_reads_top_level(client_factory) -> None:
    # 真实响应：{"msg":"成功","code":200,"upToken":"ak:sk:policy"}，不在 map 里
    client = client_factory(router({"/app/7n/getUpToken": lambda r: ok(upToken="ak:sk:policy")}))
    ticket = client.get_up_token(file_name="a.bin", file_size_kb=3, md5="m")
    assert ticket["up_token"] == "ak:sk:policy"
    assert ticket["instant"] is False


def test_download_url_redirect(client_factory) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"location": "https://cdn.test/file?a=1"})

    client = client_factory(router({"/ws/file/redirect": handler}))
    url = client.download_url("77")
    assert url == "https://cdn.test/file?a=1"
    params = seen[0].url.params
    assert params["enable"] == "1"
    assert len(params["downloadId"]) == 32
    # 明文 "77|<ms>" 是 16 字节，PKCS7 会补满一整块 → 32 字节 → 64 hex
    assert len(params["auth"]) % 32 == 0
    assert len(params["auth"]) >= 32


def test_download_url_omits_extra(client_factory) -> None:
    # 实测：同一时间戳下只差 extra，带 extra=2 会被判「参数有误」（code -1）。
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(302, headers={"location": "https://cdn.test/f"})

    client = client_factory(router({"/ws/file/redirect": handler}))
    assert client.download_url("77") == "https://cdn.test/f"
    params = seen[0].url.params
    assert "extra" not in params
    assert params["devType"] == "6"
    assert params["appToken"] == "token-abcdef"


def test_download_url_failure(client_factory) -> None:
    client = client_factory(router({"/ws/file/redirect": lambda r: httpx.Response(403, json={"msg": "无权限"})}))
    with pytest.raises(FeijiError) as caught:
        client.download_url("77")
    assert caught.value.error_code == "FJP_DOWNLOAD_URL_FAILED"


# ---------------------------------------------------------------------- 路径解析


def tree_handler(request: httpx.Request) -> httpx.Response:
    if "fileId" in request.url.params:
        # 按 id 探测：服务端对目录回空列表（见 entry_by_id 注释）。
        return ok(totalPage=1, list=[])
    folder = request.url.params["folderId"]
    listing = {
        "0": [
            {"fileType": 2, "folderId": "11", "folderName": "docs"},
            {"fileType": 1, "fileId": "90", "fileName": "root.txt", "fileSize": 1},
        ],
        "11": [
            {"fileType": 2, "folderId": "12", "folderName": "2026"},
            {"fileType": 1, "fileId": "91", "fileName": "a.txt", "fileSize": 2},
            {"fileType": 1, "fileId": "92", "fileName": "a.txt", "fileSize": 3},
        ],
        "12": [],
    }
    return ok(totalPage=1, list=listing.get(folder, []))


@pytest.fixture
def tree_client(client_factory) -> FeijiClient:
    return client_factory(router({"/app/record/file/list": tree_handler}))


def test_resolve_folder(tree_client: FeijiClient) -> None:
    assert tree_client.resolve_folder("") == "0"
    assert tree_client.resolve_folder("/") == "0"
    assert tree_client.resolve_folder("id:77") == "77"
    assert tree_client.resolve_folder("/docs/2026") == "12"
    assert tree_client.resolve_folder("docs") == "11"


def test_resolve_folder_not_a_folder(tree_client: FeijiClient) -> None:
    with pytest.raises(FeijiError) as caught:
        tree_client.resolve_folder("/root.txt")
    assert caught.value.error_code == "FJP_NOT_A_FOLDER"


def test_resolve_entry(tree_client: FeijiClient) -> None:
    assert tree_client.resolve_entry("/docs/2026")["id"] == "12"
    assert tree_client.resolve_entry("/root.txt")["id"] == "90"
    # id: 形态没有路径可查，目录只能靠「回空列表」推断
    entry = tree_client.resolve_entry("id:5")
    assert entry == {"id": "5", "name": "", "type": "folder"}


def test_entry_by_id_file(client_factory) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.params["folderId"] == "0"
        assert request.url.params["fileId"] == "71488892011"
        return ok(totalPage=1, list=[{"fileId": "71488892011", "fileName": "uniq6.txt", "fileSize": 2048}])

    client = client_factory(router({"/app/record/file/list": handler}))
    entry = client.entry_by_id("71488892011")
    assert entry["type"] == "file"
    assert entry["name"] == "uniq6.txt"
    assert entry["size_kb"] == 2048  # 服务端 fileSize 单位是 KB
    assert len(seen) == 1


def test_entry_by_id_folder(client_factory) -> None:
    client = client_factory(router({"/app/record/file/list": lambda r: ok(totalPage=0, list=[])}))
    entry = client.entry_by_id(" 2180414716 ")
    assert entry == {"id": "2180414716", "name": "", "type": "folder"}


def test_entry_by_id_requires_id(tree_client: FeijiClient) -> None:
    with pytest.raises(FeijiError) as caught:
        tree_client.entry_by_id("   ")
    assert caught.value.error_code == "FJP_BAD_ARGUMENT"


def test_resolve_entry_ambiguous(tree_client: FeijiClient) -> None:
    with pytest.raises(FeijiError) as caught:
        tree_client.resolve_entry("/docs/a.txt")
    assert caught.value.error_code == "FJP_AMBIGUOUS"


def test_resolve_entry_missing(tree_client: FeijiClient) -> None:
    with pytest.raises(FeijiError) as caught:
        tree_client.resolve_entry("/nope.txt")
    assert caught.value.error_code == "FJP_NOT_FOUND"


def test_mkdir_p_creates_missing_levels(client_factory) -> None:
    created: list[str] = []

    def list_handler(request: httpx.Request) -> httpx.Response:
        folder = request.url.params["folderId"]
        names = {0: ["docs"], 11: []}
        items = [
            {"fileType": 2, "folderId": "11", "folderName": name} for name in names.get(int(folder), [])
        ]
        return ok(totalPage=1, list=items)

    def save_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        created.append(body["folderName"])
        return ok(list=[{"id": str(100 + len(created))}])

    client = client_factory(router({"/app/record/file/list": list_handler, "/app/file/folder/save": save_handler}))
    result = client.mkdir_p("/docs/2026/q1")
    assert created == ["2026", "q1"]
    assert result["created"] is True
    assert result["id"] == "102"


def test_mkdir_p_reuses_existing(tree_client: FeijiClient) -> None:
    result = tree_client.mkdir_p("/docs/2026")
    assert result == {"id": "12", "name": "/docs/2026", "created": False}


# ---------------------------------------------------------------------- 其他


def test_normalize_item_fallback() -> None:
    assert normalize_item({"folderId": "3", "folderName": "x"})["type"] == "folder"
    assert normalize_item({"fileId": 4, "fileName": "y", "fileSize": "oops"})["size"] == 0
    assert normalize_item({"fileId": 4, "fileName": "y"})["id"] == "4"


def test_whoami_masks_secrets(client_factory) -> None:
    client = client_factory(router({}))
    info = client.whoami()
    assert info["logged_in"] is True
    assert "*" in info["token"]
    assert "token-abcdef" not in info["token"]
