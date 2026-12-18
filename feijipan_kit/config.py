"""配置与凭据存储。

优先级：环境变量 > 项目根 ``.env`` > 默认值。
凭据固定放在 ``%USERPROFILE%\\.feijipan\\auth.json``（可用 ``FJP_DIR`` 覆盖），
写入后收紧 ACL（仅当前用户可读），任何对外输出都经过 :func:`mask` 脱敏。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

try:  # python-dotenv 是可选依赖
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - 仅在缺依赖时走到

    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:  # type: ignore[misc]
        return False


load_dotenv(ROOT / ".env")

DEFAULT_API_BASE = "https://api.feijipan.com"
DEFAULT_SITE = "https://www.feijipan.com"
DEFAULT_UPLOAD_DOMAIN = "https://upload.qiniup.com"
DEFAULT_BUCKET = "wpanstore"

_TRUE = ("1", "true", "yes", "on")


def _env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or "").strip() or default


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_bool(key: str, default: bool = False) -> bool:
    raw = _env(key)
    if not raw:
        return default
    return raw.lower() in _TRUE


@dataclass
class Settings:
    """运行期配置（一次性从环境加载）。"""

    data_dir: Path
    api_base: str = DEFAULT_API_BASE
    site: str = DEFAULT_SITE
    upload_domain: str = DEFAULT_UPLOAD_DOMAIN
    bucket: str = DEFAULT_BUCKET
    dev_version: str = "131"
    dev_type: str = "6"
    dev_model: str = "chrome"
    timeout: float = 30.0
    retries: int = 2
    readonly: bool = False
    browser_channel: str = "msedge"
    extra: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls) -> "Settings":
        raw_dir = _env("FJP_DIR")
        data_dir = Path(raw_dir).expanduser() if raw_dir else Path.home() / ".feijipan"
        return cls(
            data_dir=data_dir,
            api_base=_env("FJP_API_BASE", DEFAULT_API_BASE).rstrip("/"),
            site=_env("FJP_SITE", DEFAULT_SITE).rstrip("/"),
            upload_domain=_env("FJP_UPLOAD_DOMAIN", DEFAULT_UPLOAD_DOMAIN).rstrip("/"),
            bucket=_env("FJP_BUCKET", DEFAULT_BUCKET),
            dev_version=_env("FJP_DEV_VERSION", "131"),
            dev_type=_env("FJP_DEV_TYPE", "6"),
            dev_model=_env("FJP_DEV_MODEL", "chrome"),
            timeout=float(_env_int("FJP_TIMEOUT", 30)),
            retries=max(0, _env_int("FJP_RETRIES", 2)),
            readonly=_env_bool("FJP_READONLY", False),
            browser_channel=_env("FJP_BROWSER_CHANNEL", "msedge"),
        )

    # ---- 路径 ----
    @property
    def auth_path(self) -> Path:
        return self.data_dir / "auth.json"

    @property
    def profile_dir(self) -> Path:
        return self.data_dir / "browser-profile"

    def ensure_dir(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        _harden_windows(self.data_dir, marker=self.data_dir / ".acl-ok")
        return self.data_dir


def mask(secret: str | None, keep: int = 4) -> str:
    """脱敏：只保留首尾各 ``keep`` 个字符。"""
    if not secret:
        return ""
    text = str(secret)
    if len(text) <= keep * 2:
        return "*" * len(text)
    return f"{text[:keep]}{'*' * 6}{text[-keep:]}"


def _harden_windows(path: Path, marker: Path | None = None) -> None:
    """收紧权限：Windows 移除继承权限只留当前用户，POSIX 设为 0600。

    ``marker`` 存在说明目录已经收紧过，直接跳过（目录 ACL 会被新建文件继承），
    避免每次保存凭据都起一个子进程。测试或受限环境可用 ``FJP_NO_ACL=1`` 关闭。
    """
    if _env_bool("FJP_NO_ACL"):
        return
    if marker is not None and marker.exists():
        return
    if sys.platform != "win32":
        try:
            path.chmod(0o600)
            if marker is not None:
                marker.write_text("ok", encoding="utf-8")
        except OSError:
            pass
        return
    user = os.environ.get("USERNAME")
    if not user:
        return
    try:
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        if marker is not None:
            marker.write_text("ok", encoding="utf-8")
    except (OSError, subprocess.SubprocessError):
        pass


def load_auth(settings: Settings | None = None) -> dict[str, Any]:
    """读取本地凭据，文件不存在或损坏时返回空 dict。"""
    cfg = settings or Settings.load()
    try:
        raw = cfg.auth_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def save_auth(data: dict[str, Any], settings: Settings | None = None) -> Path:
    """合并写入凭据文件（保留旧字段），返回路径。"""
    cfg = settings or Settings.load()
    cfg.ensure_dir()
    current = load_auth(cfg)
    current.update({k: v for k, v in data.items() if v is not None})
    path = cfg.auth_path
    path.write_text(
        json.dumps(current, ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )
    _harden_windows(path, marker=cfg.data_dir / ".acl-ok")
    return path


def clear_auth(settings: Settings | None = None) -> bool:
    """删除凭据文件，返回是否真的删除了。"""
    cfg = settings or Settings.load()
    try:
        cfg.auth_path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return False
