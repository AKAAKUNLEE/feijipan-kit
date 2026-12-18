"""协议签名层：AES-128-ECB + hex。

小飞机网盘的接口用一把内置常量密钥做「伪签名」：

* 时间戳   ``timestamp = hex(AES-128-ECB(str(ms), APP_SECRET))``
* 下载参数 ``downloadId = hex(AES("<fileId>|<userId>"))``、``auth = hex(AES("<fileId>|<ms>"))``

ECB 无 IV、PKCS7 填充、输出小写 hex；同一明文永远得到同一密文，
因此可以直接用固定向量做单元测试。
"""

from __future__ import annotations

import time

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

#: 网页/客户端内置的 AES 密钥（16 字节，AES-128）
APP_SECRET = b"dingHao-disk-app"

_BLOCK_BITS = 128


def aes_hex(text: str, key: bytes = APP_SECRET) -> str:
    """把 ``text`` 用 AES-128-ECB + PKCS7 加密，返回小写 hex。"""
    if len(key) not in (16, 24, 32):
        raise ValueError(f"AES 密钥长度必须是 16/24/32 字节，当前 {len(key)}")
    padder = padding.PKCS7(_BLOCK_BITS).padder()
    data = padder.update(text.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return (encryptor.update(data) + encryptor.finalize()).hex()


def now_ms() -> int:
    """当前毫秒时间戳（接口用毫秒，不是秒）。"""
    return int(time.time() * 1000)


def sign_timestamp(ts_ms: int | None = None) -> tuple[int, str]:
    """返回 ``(毫秒时间戳, 加密后的 timestamp)``。"""
    ts = now_ms() if ts_ms is None else int(ts_ms)
    return ts, aes_hex(str(ts))


def download_params(
    file_id: str | int, user_id: str | int, ts_ms: int | None = None
) -> dict[str, str]:
    """构造下载直链接口需要的 ``downloadId`` / ``auth`` / ``timestamp``。"""
    ts = now_ms() if ts_ms is None else int(ts_ms)
    return {
        "timestamp": aes_hex(str(ts)),
        "downloadId": aes_hex(f"{file_id}|{user_id}"),
        "auth": aes_hex(f"{file_id}|{ts}"),
    }
