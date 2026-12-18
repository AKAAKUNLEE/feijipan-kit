"""小飞机网盘 HTTP 客户端（协议层，无 CLI / MCP 依赖）。

接口形态：``GET|POST {api_base}/ws/*``（公开）与 ``/app/*``（需 appToken）。
所有请求都带一组公共 query（设备号 + AES 时间戳），``/app`` 另加 ``appToken``。
响应统一 ``{"code": 200, "msg": "..."}``，业务失败抛 :class:`FeijiError`。

大小字段坑位：列表返回的 ``fileSize`` 单位是 **KB**，本模块统一换算成字节放在
``size`` 字段，原始值保留在 ``size_kb``。
"""

from __future__ import annotations

import ssl
import time
from typing import Any, Iterable

import httpx

from .config import Settings, load_auth, mask, save_auth
from .crypto import download_params, sign_timestamp
from .errors import FeijiError, auth_required, readonly

_SSL_CONTEXT: ssl.SSLContext | None = None


def ssl_context() -> ssl.SSLContext:
    """复用同一个 SSL 上下文。

    直接用系统根证书，比每个进程重新解析 certifi 的 PEM 快一个数量级；
    顺便让 Windows 上安装的企业根证书也能生效。
    """
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT

BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

AUTH_KEYS = ("appToken", "token", "accessToken", "app_token", "userToken")

#: 协议字段 → 实例属性（``_remember`` 用）
FIELD_ATTRS = {
    "appToken": "token",
    "uuid": "uuid",
    "userId": "user_id",
    "account": "account",
    "username": "username",
    "password": "password",
}

#: 目录条目类型（接口用 fileType == 2 表示目录）
TYPE_FOLDER = "folder"
TYPE_FILE = "file"


def _first(mapping: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """先找顶层，再找 ``data`` 子对象，兼容不同版本的返回结构。"""
    for key in keys:
        if key in mapping and mapping[key] not in (None, ""):
            return mapping[key]
    data = mapping.get("data")
    if isinstance(data, dict):
        for key in keys:
            if key in data and data[key] not in (None, ""):
                return data[key]
    return default


def normalize_item(raw: dict[str, Any]) -> dict[str, Any]:
    """把列表接口的原始条目规整成统一结构。"""
    file_type = raw.get("fileType")
    is_folder = str(file_type) == "2" or ("folderId" in raw and "fileName" not in raw)
    if is_folder:
        item_id = raw.get("folderId") or raw.get("id")
        name = raw.get("folderName") or raw.get("name") or ""
        size_kb = 0
    else:
        item_id = raw.get("fileId") or raw.get("id")
        name = raw.get("fileName") or raw.get("name") or ""
        try:
            size_kb = int(raw.get("fileSize") or 0)
        except (TypeError, ValueError):
            size_kb = 0
    return {
        "id": str(item_id) if item_id is not None else "",
        "name": name,
        "type": TYPE_FOLDER if is_folder else TYPE_FILE,
        "size": size_kb * 1024,
        "size_kb": size_kb,
        "updated": raw.get("updTime") or raw.get("updateTime") or "",
        "file_type": file_type,
    }


def extract_share_url(payload: Any) -> str:
    """从分享接口返回里挖出分享链接（字段名随版本变化，做递归兜底）。"""
    if isinstance(payload, str):
        return payload if payload.startswith("http") else ""
    if isinstance(payload, dict):
        for key in ("shareUrl", "shareLink", "url", "link", "shortUrl"):
            value = payload.get(key)
            if isinstance(value, str) and value.startswith("http"):
                return value
        for value in payload.values():
            found = extract_share_url(value)
            if found:
                return found
    if isinstance(payload, list):
        for value in payload:
            found = extract_share_url(value)
            if found:
                return found
    return ""


class FeijiClient:
    """同步 HTTP 客户端；线程内复用同一个 httpx.Client。"""

    def __init__(
        self,
        auth: dict[str, Any] | None = None,
        settings: Settings | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        self.settings = settings or Settings.load()
        self.auth: dict[str, Any] = dict(
            auth if auth is not None else load_auth(self.settings)
        )
        self.uuid = str(self.auth.get("uuid") or "")
        self.token = str(self.auth.get("appToken") or "")
        self.user_id = str(self.auth.get("userId") or "")
        self.account = str(self.auth.get("account") or "")
        self._owns_http = http is None
        self._http = http or httpx.Client(
            timeout=self.settings.timeout,
            follow_redirects=False,
            verify=ssl_context(),
            # 不读系统代理：Windows 下 trust_env 会访问注册表，某些环境会卡十几秒
            trust_env=False,
        )

    # ------------------------------------------------------------------ 基础

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "FeijiClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    @property
    def logged_in(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": BROWSER_UA,
            "Accept": "application/json, text/plain, */*",
            "Origin": self.settings.site,
            "Referer": f"{self.settings.site}/",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }

    def _common_params(self) -> dict[str, str]:
        _, ts = sign_timestamp()
        return {
            "uuid": self.uuid,
            "devType": self.settings.dev_type,
            "devCode": self.uuid,
            "devModel": self.settings.dev_model,
            "devVersion": self.settings.dev_version,
            "appVersion": "",
            "timestamp": ts,
            "extra": "2",
        }

    def _remember(self, **fields: Any) -> None:
        """把新拿到的 uuid / token 等写回内存与磁盘。

        协议字段名与属性名不同（``appToken`` ↔ ``token``、``userId`` ↔ ``user_id``），
        这里统一映射，否则会出现「auth.json 已更新但内存还是旧 token」的问题。
        """
        changed: dict[str, Any] = {}
        for key, value in fields.items():
            if value in (None, ""):
                continue
            attr = FIELD_ATTRS.get(key, key)
            if getattr(self, attr, None) != value:
                setattr(self, attr, value)
                changed[key] = value
        if changed:
            self.auth.update(changed)
            try:
                save_auth(changed, self.settings)
            except OSError:
                pass

    def _ensure_writable(self) -> None:
        if self.settings.readonly:
            raise readonly()

    def _ensure_uuid(self) -> None:
        if self.uuid:
            return
        data = self._request("/ws/getUuid", proved=False, with_uuid=False)
        uuid = str(_first(data, "uuid", "data") or "")
        if not uuid:
            raise FeijiError(
                "FJP_UUID_MISSING",
                "获取设备号失败：接口未返回 uuid，请稍后重试。",
                error_code="FJP_UUID_MISSING",
            )
        self._remember(uuid=uuid)

    def _can_relogin(self) -> bool:
        return bool(self.auth.get("username") and self.auth.get("password"))

    def _relogin(self) -> bool:
        if not self._can_relogin():
            return False
        try:
            self.login_password(
                str(self.auth["username"]), str(self.auth["password"]), persist=False
            )
            return True
        except FeijiError:
            return False

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        proved: bool = False,
        with_uuid: bool = True,
        allow_relogin: bool = True,
        expect_json: bool = True,
    ) -> dict[str, Any] | httpx.Response:
        if with_uuid:
            self._ensure_uuid()
        if proved and not self.token:
            raise auth_required()

        query = self._common_params()
        if not with_uuid:
            query["uuid"] = ""
            query["devCode"] = ""
        if proved:
            query["appToken"] = self.token
        if params:
            query.update({k: "" if v is None else str(v) for k, v in params.items()})

        url = f"{self.settings.api_base}{path}"
        resp: httpx.Response | None = None
        for attempt in range(self.settings.retries + 1):
            try:
                resp = self._http.request(
                    method,
                    url,
                    params=query,
                    json=json_body,
                    headers=self._headers(),
                )
                break
            except httpx.HTTPError as exc:
                if attempt >= self.settings.retries:
                    raise FeijiError(
                        "FJP_NETWORK_ERROR",
                        f"请求 {path} 失败：{exc}。请检查网络/DNS，或确认 api.feijipan.com 可直连。",
                        retryable=True,
                        error_code="FJP_NETWORK_ERROR",
                    ) from exc
                time.sleep(0.5 * (attempt + 1))
        assert resp is not None

        if not expect_json:
            return resp

        try:
            data = resp.json()
        except ValueError as exc:
            raise FeijiError(
                "FJP_BAD_RESPONSE",
                f"接口 {path} 返回非 JSON（HTTP {resp.status_code}）。",
                http_status=resp.status_code,
                error_code="FJP_BAD_RESPONSE",
            ) from exc
        if not isinstance(data, dict):
            raise FeijiError(
                "FJP_BAD_RESPONSE",
                f"接口 {path} 返回结构异常（期望对象）。",
                http_status=resp.status_code,
                payload=data,
                error_code="FJP_BAD_RESPONSE",
            )

        code = data.get("code")
        if code == 200:
            return data

        try:
            code_int = int(code)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            code_int = -999

        if code_int in (-1, -2) and allow_relogin and self._relogin():
            return self._request(
                path,
                method=method,
                params=params,
                json_body=json_body,
                proved=proved,
                with_uuid=with_uuid,
                allow_relogin=False,
                expect_json=expect_json,
            )

        message = str(data.get("msg") or data.get("message") or "接口返回失败")
        raise FeijiError(
            code_int,
            message,
            retryable=code_int == -1,
            http_status=resp.status_code,
            payload=data,
        )

    # ------------------------------------------------------------------ 账号

    def login_password(
        self, username: str, password: str, *, persist: bool = True
    ) -> str:
        """账号密码登录（可选兜底，官方对第三方登录有限制，慎用）。"""
        self._ensure_uuid()
        data = self._request(
            "/ws/login",
            method="POST",
            json_body={"loginName": username, "loginPwd": password},
        )
        token = str(_first(data, "appToken", "token") or "")
        if not token:
            raise FeijiError(
                "FJP_LOGIN_FAILED",
                "登录未返回 appToken：请确认账号密码，或改用 `feijipan login` 浏览器登录。",
                error_code="FJP_LOGIN_FAILED",
                payload=data,
            )
        self._remember(appToken=token)
        if persist:
            self._remember(username=username, password=password)
        self.user_info()
        return token

    def import_token(self, token: str, uuid: str | None = None) -> dict[str, Any]:
        """手动导入 token（最保守的接入方式），校验后落盘。"""
        if uuid:
            self._remember(uuid=uuid)
        self._remember(appToken=token)
        info = self.user_info()
        return info

    def user_info(self) -> dict[str, Any]:
        """账号信息 + 容量；顺带回填 userId / account。"""
        data = self._request("/app/user/account/map", proved=True)
        mapping = _first(data, "map") or {}
        if not isinstance(mapping, dict):
            mapping = {}
        user_id = str(mapping.get("userId") or "")
        account = str(mapping.get("account") or "")
        if user_id or account:
            self._remember(userId=user_id, account=account)
        used = mapping.get("usedSize")
        total = mapping.get("totalSize")
        return {
            "userId": user_id,
            "account": account,
            "used": used,
            "total": total,
            "raw": mapping,
        }

    def quota(self) -> dict[str, Any]:
        info = self.user_info()
        return {
            "account": info["account"],
            "used": info["used"],
            "total": info["total"],
            "note": "used/total 由接口直接给出，单位以网页端显示为准",
        }

    def whoami(self) -> dict[str, Any]:
        return {
            "logged_in": self.logged_in,
            "account": self.account,
            "userId": self.user_id,
            "token": mask(self.token),
            "uuid": mask(self.uuid),
            "api_base": self.settings.api_base,
            "data_dir": str(self.settings.data_dir),
            "readonly": self.settings.readonly,
        }

    # ------------------------------------------------------------------ 上传凭证

    def request(self, path: str, **kwargs: Any) -> dict[str, Any]:
        """对外暴露的请求入口（供 transfer 层调用，参数同 ``_request``）。"""
        data = self._request(path, **kwargs)
        if not isinstance(data, dict):  # pragma: no cover - expect_json=False 时才会发生
            raise FeijiError(
                "FJP_BAD_RESPONSE",
                f"接口 {path} 返回的不是 JSON 对象。",
                error_code="FJP_BAD_RESPONSE",
            )
        return data

    def get_up_token(
        self,
        *,
        file_name: str,
        file_size_kb: int,
        folder_id: str | int = "0",
        md5: str = "",
        file_id: str = "",
        type: int = 1,
    ) -> dict[str, Any]:
        """换七牛上传凭证；``instant`` 为真表示可秒传。"""
        data = self._request(
            "/app/7n/getUpToken",
            method="POST",
            proved=True,
            json_body={
                "fileName": file_name,
                "fileSize": int(file_size_kb),
                "folderId": str(folder_id),
                "md5": md5,
                "fileId": file_id,
                "type": type,
            },
        )
        mapping = _first(data, "map") or {}
        if isinstance(mapping, list):
            mapping = mapping[0] if mapping and isinstance(mapping[0], dict) else {}
        if not isinstance(mapping, dict):
            mapping = {}
        # 实际响应把 upToken 直接放在顶层：{"msg":"成功","code":200,"upToken":"..."}
        up_token = str(_first(data, "upToken", "up_token") or mapping.get("upToken") or "")
        instant_id = str(_first(data, "fileId", "file_id") or mapping.get("fileId") or "")
        return {
            "up_token": up_token,
            "file_id": instant_id,
            "key": str(_first(data, "key") or mapping.get("key") or ""),
            "instant": bool(instant_id) and up_token in ("-1", ""),
            "raw": mapping or data,
        }

    # ------------------------------------------------------------------ 路径解析

    def resolve_folder(self, spec: str | int | None) -> str:
        """把 ``/a/b``、目录 id、``id:xxx`` 或根目录名解析成 folderId。"""
        text = str(spec or "").strip()
        if text in ("", "/", "0", "root"):
            return "0"
        if text.startswith("id:"):
            return text[3:].strip()
        if text.startswith("/"):
            folder = "0"
            for segment in [s for s in text.split("/") if s]:
                item = self._child(folder, segment)
                if item["type"] != TYPE_FOLDER:
                    raise FeijiError(
                        "FJP_NOT_A_FOLDER",
                        f"{segment} 不是目录，无法继续向下查找：{text}",
                        error_code="FJP_NOT_A_FOLDER",
                    )
                folder = item["id"]
            return folder
        if text.isdigit():
            return text
        item = self._child("0", text)
        if item["type"] != TYPE_FOLDER:
            raise FeijiError(
                "FJP_NOT_A_FOLDER",
                f"{text} 是文件而不是目录：如需操作文件请用文件 id。",
                error_code="FJP_NOT_A_FOLDER",
            )
        return item["id"]

    def entry_by_id(self, entry_id: str) -> dict[str, Any]:
        """按 id 探测条目类型（``id:`` 形态没有路径可逐级查）。

        实测 ``/app/record/file/list`` 支持 ``fileId`` 过滤且不要求 ``folderId``
        命中父目录：命中文件时回一条记录（带 ``fileName``/``fileSize``），
        目录则回空列表。文件名只有这条路径能拿到，所以顺带复用。
        """
        entry_id = str(entry_id or "").strip()
        if not entry_id:
            raise FeijiError(
                "FJP_BAD_ARGUMENT",
                "id: 后面缺少数字 id。",
                error_code="FJP_BAD_ARGUMENT",
            )
        data = self._request(
            "/app/record/file/list",
            proved=True,
            params={"folderId": "0", "fileId": entry_id, "page": 1, "limit": 1},
        )
        items = data.get("list") or []
        if items and isinstance(items[0], dict):
            return normalize_item(items[0])
        return {"id": entry_id, "name": "", "type": TYPE_FOLDER}

    def resolve_entry(self, spec: str | int) -> dict[str, Any]:
        """把 ``/a/b.txt``、``id:xxx`` 或根目录下的名字解析成条目。"""
        text = str(spec or "").strip()
        if not text:
            raise FeijiError(
                "FJP_BAD_ARGUMENT",
                "缺少目标：请传入路径（如 /docs/a.txt）或 id:xxx。",
                error_code="FJP_BAD_ARGUMENT",
            )
        if text.startswith("id:"):
            return self.entry_by_id(text[3:].strip())
        if text.startswith("/"):
            segments = [s for s in text.split("/") if s]
            if not segments:
                raise FeijiError(
                    "FJP_BAD_ARGUMENT",
                    "不能对根目录执行该操作。",
                    error_code="FJP_BAD_ARGUMENT",
                )
            folder = "0"
            for segment in segments[:-1]:
                parent = self._child(folder, segment)
                if parent["type"] != TYPE_FOLDER:
                    raise FeijiError(
                        "FJP_NOT_A_FOLDER",
                        f"{segment} 不是目录：{text}",
                        error_code="FJP_NOT_A_FOLDER",
                    )
                folder = parent["id"]
            return self._child(folder, segments[-1])
        return self._child("0", text)

    def _child(self, folder_id: str, name: str) -> dict[str, Any]:
        """在目录内按名字找唯一子项（精确优先）。"""
        matches = self.find(name, folder_id)
        exact = [item for item in matches if item["name"] == name]
        candidates = exact or matches
        if not candidates:
            raise FeijiError(
                "FJP_NOT_FOUND",
                f"目录 {folder_id} 下找不到 {name}：请先用 `feijipan ls` 确认名称。",
                error_code="FJP_NOT_FOUND",
            )
        if len(candidates) > 1:
            ids = ", ".join(f"{item['name']}(id:{item['id']})" for item in candidates)
            raise FeijiError(
                "FJP_AMBIGUOUS",
                f"{name} 有多个匹配：{ids}；请改用 id:xxx 指定。",
                error_code="FJP_AMBIGUOUS",
            )
        return candidates[0]

    def mkdir_p(self, spec: str) -> dict[str, Any]:
        """逐级创建目录（已存在则复用），返回最末级目录。"""
        text = str(spec or "").strip()
        if text in ("", "/", "0", "root"):
            return {"id": "0", "name": "/", "created": False}
        if text.startswith("id:"):
            return {"id": text[3:], "name": text, "created": False}
        segments = [s for s in text.split("/") if s]
        folder = "0"
        created_any = False
        for segment in segments:
            try:
                item = self._child(folder, segment)
                if item["type"] != TYPE_FOLDER:
                    raise FeijiError(
                        "FJP_NOT_A_FOLDER",
                        f"{segment} 是文件，不能当目录使用。",
                        error_code="FJP_NOT_A_FOLDER",
                    )
                folder = item["id"]
                continue
            except FeijiError as exc:
                if exc.error_code not in ("FJP_NOT_FOUND",):
                    raise
            result = self.create_folder(folder, segment)
            created_any = True
            if not result["id"]:
                item = self._child(folder, segment)
                folder = item["id"]
            else:
                folder = result["id"]
        return {"id": folder, "name": text, "created": created_any}

    # ------------------------------------------------------------------ 目录

    def list_folder(
        self,
        folder_id: str | int = "0",
        *,
        type: int = 0,
        limit: int = 60,
        all_pages: bool = False,
        max_pages: int = 200,
    ) -> list[dict[str, Any]]:
        """列出目录内容；``all_pages=True`` 时自动翻页直到 ``totalPage``。"""
        items: list[dict[str, Any]] = []
        offset = 1
        while True:
            data = self._request(
                "/app/record/file/list",
                proved=True,
                params={
                    "offset": offset,
                    "limit": limit,
                    "folderId": folder_id,
                    "type": type,
                },
            )
            raw_list = _first(data, "list") or []
            if isinstance(raw_list, dict):
                raw_list = list(raw_list.values())
            items.extend(normalize_item(item) for item in raw_list if isinstance(item, dict))

            total_page = int(_first(data, "totalPage", default=1) or 1)
            if not all_pages or offset >= total_page or offset >= max_pages:
                break
            offset += 1
        return items

    def find(self, name: str, folder_id: str | int = "0") -> list[dict[str, Any]]:
        """按名称查找（先精确匹配，再包含匹配）。"""
        items = self.list_folder(folder_id, all_pages=True)
        exact = [item for item in items if item["name"] == name]
        if exact:
            return exact
        return [item for item in items if name in item["name"]]

    def create_folder(
        self, parent_id: str | int, name: str, desc: str = ""
    ) -> dict[str, Any]:
        self._ensure_writable()
        data = self._request(
            "/app/file/folder/save",
            method="POST",
            proved=True,
            json_body={"folderId": str(parent_id), "folderName": name, "folderDesc": desc},
        )
        raw_list = _first(data, "list") or []
        new_id = ""
        if isinstance(raw_list, list) and raw_list:
            first = raw_list[0]
            if isinstance(first, dict):
                new_id = str(first.get("id") or first.get("folderId") or "")
        return {"id": new_id, "name": name, "parent_id": str(parent_id)}

    def rename(
        self,
        target_id: str | int,
        new_name: str,
        *,
        is_dir: bool,
        desc: str = "",
    ) -> dict[str, Any]:
        self._ensure_writable()
        if is_dir:
            self._request(
                "/app/file/folder/edit",
                method="POST",
                proved=True,
                json_body={
                    "folderId": str(target_id),
                    "folderName": new_name,
                    "folderDesc": desc,
                },
            )
        else:
            self._request(
                "/app/file/edit",
                method="POST",
                proved=True,
                json_body={
                    "fileId": str(target_id),
                    "fileName": new_name,
                    "fileDesc": desc,
                },
            )
        return {"id": str(target_id), "name": new_name, "type": TYPE_FOLDER if is_dir else TYPE_FILE}

    def move(
        self, ids: Iterable[str | int], target_id: str | int, *, is_dir: bool
    ) -> dict[str, Any]:
        self._ensure_writable()
        joined = ",".join(str(i) for i in ids)
        self._request(
            "/app/file/folder/move",
            method="POST",
            proved=True,
            json_body={
                "fileIds": "" if is_dir else joined,
                "folderIds": joined if is_dir else "",
                "targetId": str(target_id),
            },
        )
        return {"moved": joined, "target_id": str(target_id)}

    def delete(self, ids: Iterable[str | int], *, is_dir: bool, status: int = 0) -> dict[str, Any]:
        self._ensure_writable()
        joined = ",".join(str(i) for i in ids)
        self._request(
            "/app/file/delete",
            method="POST",
            proved=True,
            json_body={
                "fileIds": "" if is_dir else joined,
                "folderIds": joined if is_dir else "",
                "status": status,
            },
        )
        return {"deleted": joined, "type": TYPE_FOLDER if is_dir else TYPE_FILE}

    # ------------------------------------------------------------------ 分享

    def share(
        self,
        *,
        file_ids: Iterable[str | int] = (),
        folder_ids: Iterable[str | int] = (),
        days: int = 0,
        code: str = "",
        amt: str = "",
        share_id: str = "",
    ) -> dict[str, Any]:
        """创建分享链接；返回接口原始响应 + 尽力解析出的 ``share_url``。"""
        self._ensure_writable()
        files = ",".join(str(i) for i in file_ids)
        folders = ",".join(str(i) for i in folder_ids)
        if not files and not folders:
            raise FeijiError(
                "FJP_BAD_ARGUMENT",
                "分享至少需要一个文件或目录 id：请先用 `feijipan ls` 获取。",
                error_code="FJP_BAD_ARGUMENT",
            )
        data = self._request(
            "/app/share/url",
            method="POST",
            proved=True,
            json_body={
                "shareId": share_id,
                "fileIds": files,
                "folderIds": folders,
                "code": code,
                "amt": amt,
                "term": days,
                "showRecommend": 0,
                "showUpTime": 1,
                "showDownloads": 1,
                "showComments": 1,
                "showStars": 1,
                "showLikes": 1,
            },
        )
        share_url = extract_share_url(data)
        return {
            "share_url": share_url,
            "file_ids": files,
            "folder_ids": folders,
            "days": days,
            "code": code,
            "raw": data,
        }

    # ------------------------------------------------------------------ 下载

    def download_url(self, file_id: str | int) -> str:
        """取下载直链：接口 302 到 CDN 地址。"""
        if not self.user_id:
            self.user_info()
        if not self.user_id:
            raise FeijiError(
                "FJP_NO_USER_ID",
                "缺少 userId，无法生成下载参数：请重新运行 `feijipan login`。",
                error_code="FJP_NO_USER_ID",
            )
        # 网页端 downloadSingleDataBrowser() 的参数集：没有 extra。
        # 实测带上 extra=2 会被服务端判「参数有误」（code -1），必须去掉。
        query = self._common_params()
        query.pop("extra", None)
        query["appToken"] = self.token
        query["enable"] = "1"
        query.update(download_params(file_id, self.user_id))

        resp = self._http.get(
            f"{self.settings.api_base}/ws/file/redirect",
            params=query,
            headers=self._headers(),
            follow_redirects=False,
        )
        location = resp.headers.get("location")
        if resp.status_code in (301, 302, 303, 307, 308) and location:
            return location
        message = "下载直链获取失败"
        try:
            body = resp.json()
            message = str(body.get("msg") or message)
        except ValueError:
            pass
        raise FeijiError(
            resp.status_code,
            f"{message}（HTTP {resp.status_code}）",
            http_status=resp.status_code,
            error_code="FJP_DOWNLOAD_URL_FAILED",
        )
