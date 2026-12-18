"""测试夹具：隔离配置目录，提供基于 MockTransport 的离线客户端。"""

from __future__ import annotations

from typing import Any, Callable

import httpx
import pytest

from feijipan_kit.client import FeijiClient
from feijipan_kit.config import Settings

Handler = Callable[[httpx.Request], httpx.Response]

DEFAULT_AUTH: dict[str, Any] = {
    "uuid": "dev-0001",
    "appToken": "token-abcdef",
    "userId": "42",
    "account": "demo@example.com",
}


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """所有测试都写到临时目录，避免污染 ~/.feijipan。"""
    monkeypatch.setenv("FJP_DIR", str(tmp_path / "fjp"))
    monkeypatch.setenv("FJP_API_BASE", "https://api.test")
    monkeypatch.setenv("FJP_UPLOAD_DOMAIN", "https://upload.test")
    monkeypatch.setenv("FJP_NO_ACL", "1")
    monkeypatch.delenv("FJP_READONLY", raising=False)
    return tmp_path


@pytest.fixture
def client_factory():
    """构造注入 MockTransport 的客户端；auth=None 时使用默认已登录凭据。"""
    created: list[FeijiClient] = []

    def make(handler: Handler, auth: dict[str, Any] | None = None) -> FeijiClient:
        settings = Settings.load()
        http = httpx.Client(transport=httpx.MockTransport(handler))
        client = FeijiClient(
            auth=dict(DEFAULT_AUTH if auth is None else auth),
            settings=settings,
            http=http,
        )
        created.append(client)
        return client

    yield make
    for client in created:
        client.close()
