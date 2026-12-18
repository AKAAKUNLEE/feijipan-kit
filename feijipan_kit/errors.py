"""统一错误类型。

接口约定：HTTP 200 + ``{"code": 200, "msg": "..."}`` 为成功；其余都算失败。
``code == -2`` 表示登录态失效，``code == -1`` 表示需要重试（也可能伴随登录态问题）。

所有对外暴露的错误都带 ``error_code`` 与「下一步怎么办」的提示文案，
CLI 与 MCP 直接复用，避免调用方拿到无信息量的 ``500``。
"""

from __future__ import annotations

from typing import Any

#: 业务码 → (稳定错误码, 默认提示)
CODE_MAP: dict[int, tuple[str, str]] = {
    -1: (
        "FJP_UPSTREAM_ERROR",
        "接口返回 -1：请稍后重试；若持续失败，重新运行 `feijipan login`。",
    ),
    -2: (
        "FJP_AUTH_EXPIRED",
        "登录态已失效：请重新运行 `feijipan login`（浏览器登录后自动抓取 token）。",
    ),
    401: ("FJP_AUTH_EXPIRED", "登录态已失效：请重新运行 `feijipan login`。"),
    403: ("FJP_FORBIDDEN", "当前账号无权执行该操作（可能触发风控或权限不足）。"),
    404: ("FJP_NOT_FOUND", "目标不存在：请先用 `feijipan ls` 确认文件/目录 id。"),
    500: ("FJP_SERVER_ERROR", "服务端错误：请稍后重试。"),
}


class FeijiError(Exception):
    """接口调用失败。``code`` 为上游业务码，``http_status`` 为 HTTP 状态码。"""

    def __init__(
        self,
        code: int | str,
        message: str,
        *,
        retryable: bool = False,
        http_status: int | None = None,
        payload: Any = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.http_status = http_status
        self.payload = payload
        self.error_code = error_code or self._guess_code(code)

    @staticmethod
    def _guess_code(code: int | str) -> str:
        try:
            key = int(code)
        except (TypeError, ValueError):
            return "FJP_UNKNOWN_ERROR"
        return CODE_MAP.get(key, ("FJP_UNKNOWN_ERROR", ""))[0]

    @property
    def hint(self) -> str:
        try:
            key = int(self.code)
        except (TypeError, ValueError):
            return ""
        return CODE_MAP.get(key, ("", ""))[1]

    @property
    def text(self) -> str:
        """``message`` + 建议动作，用于 CLI 人类可读输出。"""
        return f"{self.message} {self.hint}".strip()

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "error": {
                "error_code": self.error_code,
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
                "http_status": self.http_status,
            }
        }
        if self.hint:
            data["error"]["hint"] = self.hint
        if self.payload is not None:
            data["error"]["payload"] = self.payload
        return data


def auth_required(message: str = "尚未登录小飞机网盘") -> FeijiError:
    """未登录时的标准错误，文案必须自带可执行动作。"""
    return FeijiError(
        "AUTH_REQUIRED",
        f"{message}：请先运行 `feijipan login` 完成浏览器登录。",
        error_code="FJP_AUTH_REQUIRED",
    )


def readonly(message: str = "当前处于只读模式（FJP_READONLY=true）") -> FeijiError:
    """写操作被只读开关拦截。"""
    return FeijiError(
        "READONLY",
        f"{message}：如需写入请设置环境变量 FJP_READONLY=false 后重启进程。",
        error_code="FJP_READONLY",
    )
