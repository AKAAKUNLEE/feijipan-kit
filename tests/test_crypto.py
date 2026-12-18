"""协议签名层：AES-128-ECB 已知向量（用 openssl 独立验证过）。"""

from __future__ import annotations

import base64
import binascii

import pytest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from feijipan_kit.crypto import APP_SECRET, aes_hex, download_params, sign_timestamp

#: printf '1700000000000' | openssl enc -aes-128-ecb -K 64696e6748616f2d6469736b2d617070
VECTOR_IN = "1700000000000"
VECTOR_OUT = "fff653ea6768a22eab8cea3d83a8693c"


def _decrypt(hex_text: str, key: bytes = APP_SECRET) -> str:
    raw = binascii.unhexlify(hex_text)
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    padded = decryptor.update(raw) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode("utf-8")


def test_known_vector() -> None:
    assert aes_hex(VECTOR_IN) == VECTOR_OUT


def test_output_shape_and_roundtrip() -> None:
    out = aes_hex("hello-小飞机")
    assert len(out) % 32 == 0 and out == out.lower()
    assert _decrypt(out) == "hello-小飞机"


def test_deterministic_and_sensitive() -> None:
    assert aes_hex("abc") == aes_hex("abc")
    assert aes_hex("abc") != aes_hex("abd")


def test_padding_block_boundary() -> None:
    # 16 字节整块也要补满一整块
    assert len(aes_hex("a" * 16)) == 64


def test_bad_key_length() -> None:
    with pytest.raises(ValueError):
        aes_hex("x", key=b"short")


def test_sign_timestamp() -> None:
    ts, signed = sign_timestamp(1700000000000)
    assert ts == 1700000000000
    assert signed == VECTOR_OUT


def test_download_params() -> None:
    params = download_params("file-1", "user-9", ts_ms=1700000000000)
    assert set(params) == {"timestamp", "downloadId", "auth"}
    assert params["timestamp"] == VECTOR_OUT
    assert _decrypt(params["downloadId"]) == "file-1|user-9"
    assert _decrypt(params["auth"]) == "file-1|1700000000000"
    # hex 解码后是合法密文，长度 16 的倍数
    assert len(base64.b16decode(params["auth"].upper())) % 16 == 0
