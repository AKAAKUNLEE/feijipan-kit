"""浏览器登录：复用本机 Edge/Chrome，抓取网页端 token。

小飞机网盘没有公开 API，官方明确限制第三方登录，因此默认走「打开浏览器 → 用户自己
登录 → 读取网页端存储里的 token」这条最保守的路径：不发送账号密码，不模拟登录请求，
只读取当前会话已经拿到的凭据。

登录成功会把 ``appToken`` / ``uuid`` / ``userId`` / ``account`` 落到
``~/.feijipan/auth.json``，后续 CLI 与 MCP 直接复用。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from .client import FeijiClient
from .config import Settings, save_auth
from .errors import FeijiError

#: 网页端可能存放 token 的键名（大小写不敏感，且额外匹配任何含 token 的键）
TOKEN_KEYS = ("appToken", "token", "accessToken", "app_token", "userToken", "user_token")
UUID_KEYS = ("uuid", "devCode", "deviceId", "devUuid")

_STORAGE_JS = """
() => {
  const dump = (store) => {
    const out = {};
    for (let i = 0; i < store.length; i += 1) {
      const key = store.key(i);
      out[key] = store.getItem(key);
    }
    return out;
  };
  return {
    local: dump(window.localStorage),
    session: dump(window.sessionStorage),
    cookie: document.cookie || "",
    href: location.href,
  };
}
"""


def _status(printer: Callable[[str], None] | None, text: str) -> None:
    if printer:
        printer(text)


def _flatten(storage: dict[str, Any]) -> dict[str, str]:
    """把 localStorage/sessionStorage/cookie 拍平成 ``key -> value``。"""
    flat: dict[str, str] = {}
    for scope in ("local", "session"):
        block = storage.get(scope) or {}
        if isinstance(block, dict):
            for key, value in block.items():
                if isinstance(value, str):
                    flat[f"{scope}.{key}"] = value
    cookie = storage.get("cookie") or ""
    for part in str(cookie).split(";"):
        if "=" in part:
            key, value = part.split("=", 1)
            flat[f"cookie.{key.strip()}"] = value.strip()
    return flat


def _candidates(flat: dict[str, str]) -> list[tuple[str, str, str]]:
    """返回 ``(来源, token, uuid)`` 候选列表，优先精确键名。"""
    uuid = ""
    for key, value in flat.items():
        short = key.split(".", 1)[-1]
        if short.lower() in {k.lower() for k in UUID_KEYS} and value:
            uuid = value
            break

    found: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for key, value in flat.items():
        short = key.split(".", 1)[-1]
        lower = short.lower()
        exact = lower in {k.lower() for k in TOKEN_KEYS}
        loose = "token" in lower
        token = value.strip().strip('"')
        # 有些前端把整份登录信息存成 JSON，如 {"appToken":"xxx"}，键名里没有 token
        if token.startswith("{"):
            try:
                parsed = json.loads(token)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                token = str(
                    parsed.get("appToken") or parsed.get("token") or parsed.get("accessToken") or ""
                )
        elif not (exact or loose):
            continue
        token = token.strip()
        if not token or len(token) < 8 or token in seen:
            continue
        seen.add(token)
        found.append((key, token, uuid))
    return found


def _try_token(settings: Settings, token: str, uuid: str) -> dict[str, Any] | None:
    """用候选 token 调一次账号接口验证；成功返回账号信息。"""
    client = FeijiClient(auth={}, settings=settings)
    try:
        if uuid:
            client.uuid = uuid
        client.token = token
        info = client.user_info()
        if not info.get("account") and not info.get("userId"):
            return None
        info["uuid"] = client.uuid
        return info
    except FeijiError:
        return None
    finally:
        client.close()


def login(
    settings: Settings | None = None,
    *,
    timeout: float = 300.0,
    channel: str | None = None,
    headless: bool = False,
    on_status: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """打开浏览器等用户登录，抓到 token 后落盘并返回账号信息。"""
    cfg = settings or Settings.load()
    cfg.ensure_dir()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover - 依赖缺失路径
        raise FeijiError(
            "FJP_PLAYWRIGHT_MISSING",
            "缺少 playwright：请先安装 `pip install \"feijipan-kit[browser]\"` 并执行 "
            "`playwright install msedge`（或安装 Edge 浏览器）。",
            error_code="FJP_PLAYWRIGHT_MISSING",
        ) from exc

    chosen = channel if channel is not None else cfg.browser_channel
    _status(on_status, f"打开浏览器（{chosen or 'chromium'}），请在页面中完成登录……")

    with sync_playwright() as pw:
        context = None
        errors: list[str] = []
        for candidate in [chosen, None]:
            try:
                kwargs: dict[str, Any] = {
                    "user_data_dir": str(cfg.profile_dir),
                    "headless": headless,
                    "viewport": {"width": 1280, "height": 900},
                    "args": ["--disable-blink-features=AutomationControlled"],
                }
                if candidate:
                    kwargs["channel"] = candidate
                context = pw.chromium.launch_persistent_context(**kwargs)
                break
            except Exception as exc:  # noqa: BLE001 - playwright 异常类型不稳定
                errors.append(f"{candidate or 'chromium'}: {exc}")
        if context is None:
            raise FeijiError(
                "FJP_BROWSER_LAUNCH_FAILED",
                "无法启动浏览器：请确认已安装 Edge/Chrome，或用 --channel chromium 并执行 "
                f"`playwright install chromium`。详情：{'; '.join(errors)}",
                error_code="FJP_BROWSER_LAUNCH_FAILED",
            )

        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(cfg.site, wait_until="domcontentloaded", timeout=60_000)
            deadline = time.time() + max(10.0, timeout)
            last_report = 0.0
            while time.time() < deadline:
                if not context.pages:
                    raise FeijiError(
                        "FJP_LOGIN_CANCELLED",
                        "浏览器窗口已关闭，登录未完成。",
                        error_code="FJP_LOGIN_CANCELLED",
                    )
                for current in list(context.pages):
                    try:
                        storage = current.evaluate(_STORAGE_JS)
                    except Exception:  # noqa: BLE001 - 页面切换/刷新时读取会失败
                        continue
                    if not isinstance(storage, dict):
                        continue
                    for source, token, uuid in _candidates(_flatten(storage)):
                        info = _try_token(cfg, token, uuid)
                        if not info:
                            continue
                        payload = {
                            "appToken": token,
                            "uuid": info.get("uuid") or uuid,
                            "userId": info.get("userId") or "",
                            "account": info.get("account") or "",
                            "source": f"browser:{source}",
                            "obtained_at": int(time.time()),
                        }
                        save_auth(payload, cfg)
                        _status(on_status, f"登录成功：{payload['account'] or payload['userId']}")
                        return {
                            "ok": True,
                            "account": payload["account"],
                            "userId": payload["userId"],
                            "uuid": payload["uuid"],
                            "source": payload["source"],
                            "auth_path": str(cfg.auth_path),
                        }
                if time.time() - last_report > 20:
                    last_report = time.time()
                    _status(on_status, "尚未检测到登录态，请在浏览器中完成登录（关闭窗口即取消）……")
                page.wait_for_timeout(2000)
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响结果
                pass

    raise FeijiError(
        "FJP_LOGIN_TIMEOUT",
        f"等待 {int(timeout)} 秒仍未检测到登录态：请确认已登录 www.feijipan.com 后重试。",
        error_code="FJP_LOGIN_TIMEOUT",
    )


def discover(
    settings: Settings | None = None,
    *,
    timeout: float = 120.0,
    out_path: str | Path | None = None,
    channel: str | None = None,
    headless: bool = False,
    on_status: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """抓取网页端真实请求，用于校准接口字段（token 一律脱敏）。"""
    from .config import mask

    cfg = settings or Settings.load()
    cfg.ensure_dir()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:  # pragma: no cover
        raise FeijiError(
            "FJP_PLAYWRIGHT_MISSING",
            "缺少 playwright：请先安装 `pip install \"feijipan-kit[browser]\"`。",
            error_code="FJP_PLAYWRIGHT_MISSING",
        ) from exc

    records: list[dict[str, Any]] = []
    target = Path(out_path) if out_path else cfg.data_dir / "discover.json"

    def on_response(response: Any) -> None:
        url = response.url
        if "feijipan.com" not in url or not ("/ws/" in url or "/app/" in url):
            return
        entry: dict[str, Any] = {
            "method": response.request.method,
            "url": url,
            "status": response.status,
            "request_body": response.request.post_data,
        }
        try:
            body = response.text()
            entry["response_body"] = body[:4000]
        except Exception:  # noqa: BLE001
            entry["response_body"] = ""
        records.append(entry)

    _status(on_status, "打开浏览器并记录接口请求，请操作一会儿（登录 / 列表 / 上传 / 分享）……")
    storage_dump: dict[str, Any] = {}
    with sync_playwright() as pw:
        context = None
        for candidate in [channel or cfg.browser_channel, None]:
            try:
                kwargs: dict[str, Any] = {
                    "user_data_dir": str(cfg.profile_dir),
                    "headless": headless,
                    "viewport": {"width": 1280, "height": 900},
                }
                if candidate:
                    kwargs["channel"] = candidate
                context = pw.chromium.launch_persistent_context(**kwargs)
                break
            except Exception:  # noqa: BLE001
                continue
        if context is None:
            raise FeijiError(
                "FJP_BROWSER_LAUNCH_FAILED",
                "无法启动浏览器：请确认已安装 Edge/Chrome。",
                error_code="FJP_BROWSER_LAUNCH_FAILED",
            )
        try:
            context.on("response", on_response)
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(cfg.site, wait_until="domcontentloaded", timeout=60_000)
            deadline = time.time() + max(10.0, timeout)
            while time.time() < deadline:
                if not context.pages:
                    break
                page.wait_for_timeout(2000)
            if context.pages:
                try:
                    storage_dump = context.pages[0].evaluate(_STORAGE_JS)
                except Exception:  # noqa: BLE001
                    storage_dump = {}
        finally:
            try:
                context.close()
            except Exception:  # noqa: BLE001
                pass

    flat = _flatten(storage_dump if isinstance(storage_dump, dict) else {})
    masked = {key: (mask(value) if "token" in key.lower() else value) for key, value in flat.items()}
    payload = {
        "generated_at": int(time.time()),
        "site": cfg.site,
        "api_base": cfg.api_base,
        "storage": masked,
        "requests": records,
        "hint": "token 已脱敏；share / upload 返回字段以 requests 中的 response_body 为准。",
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    _status(on_status, f"已记录 {len(records)} 条请求 → {target}")
    return {"ok": True, "path": str(target), "requests": len(records), "keys": sorted(masked)}
