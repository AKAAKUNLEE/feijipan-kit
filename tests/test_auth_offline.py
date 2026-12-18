"""浏览器凭据提取逻辑测试（不启动浏览器）。"""

from __future__ import annotations

from pathlib import Path

from feijipan_kit.auth import _candidates, _flatten, resolve_channel
from feijipan_kit.config import Settings


def test_flatten_all_sources() -> None:
    storage = {
        "local": {"appToken": "abc"},
        "session": {"other": "1"},
        "cookie": "a=b; hy_token=xyz",
    }
    flat = _flatten(storage)
    assert flat["local.appToken"] == "abc"
    assert flat["session.other"] == "1"
    assert flat["cookie.hy_token"] == "xyz"


def test_candidates_prefers_token_keys() -> None:
    flat = {"local.appToken": "token-value-1234", "local.uuid": "dev-uuid"}
    found = _candidates(flat)
    assert found[0][1] == "token-value-1234"
    assert found[0][2] == "dev-uuid"


def test_candidates_reads_json_value() -> None:
    flat = {"local.userInfo": '{"appToken":"json-token-99"}'}
    found = _candidates(flat)
    assert found == [("local.userInfo", "json-token-99", "")]


def test_candidates_skips_short_and_duplicates() -> None:
    flat = {
        "local.token": "short",
        "local.token2": "same-token-value",
        "session.token3": "same-token-value",
        "cookie.token4": "another-token",
    }
    tokens = [item[1] for item in _candidates(flat)]
    assert tokens == ["same-token-value", "another-token"]


def test_candidates_empty_when_nothing_matches() -> None:
    assert _candidates({"local.foo": "bar"}) == []


def test_candidates_reads_nested_vuex_payload() -> None:
    # 真实网页端：localStorage['disk-pc-vuex'] = {"common":{"appToken":"…"}}
    flat = {"local.disk-pc-vuex": '{"common":{"appToken":"nested-token-value"},"vip":{}}'}
    assert _candidates(flat) == [("local.disk-pc-vuex#common.appToken", "nested-token-value", "")]


def test_candidates_reads_nested_uuid() -> None:
    flat = {"local.disk-pc-vuex": '{"common":{"appToken":"nested-token-value","uuid":"dev-1234"}}'}
    assert _candidates(flat)[0][2] == "dev-1234"


def _settings(channel: str) -> Settings:
    return Settings(data_dir=Path("/tmp/fjp-test"), browser_channel=channel)


def test_resolve_channel_empty_string_falls_back_to_config() -> None:
    # CLI 的 --channel 默认是 ""，不能顶掉 FJP_BROWSER_CHANNEL（默认 msedge）
    assert resolve_channel("", _settings("msedge")) == "msedge"
    assert resolve_channel(None, _settings("chrome")) == "chrome"


def test_resolve_channel_explicit_wins() -> None:
    assert resolve_channel("chrome", _settings("msedge")) == "chrome"
    assert resolve_channel("  ", _settings("msedge")) == "msedge"


def test_resolve_channel_blank_config_means_bundled_chromium() -> None:
    assert resolve_channel("", _settings("")) is None
    assert resolve_channel(None, _settings("  ")) is None
