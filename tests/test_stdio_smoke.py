"""stdio 冒烟测试：真实拉起 MCP Server，走 initialize + tools/list。

这条测试同时守住两个容易回归的点：
1. 工具注册没丢（数量与名称）；
2. stdout 只有 JSON-RPC，没有被 print/日志污染。
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading

EXPECTED = {
    "fjp_status",
    "fjp_login",
    "fjp_logout",
    "fjp_quota",
    "fjp_list",
    "fjp_mkdir",
    "fjp_rename",
    "fjp_move",
    "fjp_delete",
    "fjp_upload",
    "fjp_download",
    "fjp_share",
    "fjp_discover",
}


def _reader(stream, sink: "queue.Queue[str | None]") -> None:
    for line in stream:
        sink.put(line)
    sink.put(None)


def test_stdio_tools_list(tmp_path) -> None:
    env = dict(os.environ)
    env["FJP_DIR"] = str(tmp_path / "fjp")
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.Popen(
        [sys.executable, "-m", "feijipan_kit.server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        bufsize=1,
        env=env,
    )
    assert proc.stdin and proc.stdout
    sink: "queue.Queue[str | None]" = queue.Queue()
    threading.Thread(target=_reader, args=(proc.stdout, sink), daemon=True).start()

    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "0"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
    ]
    for message in messages:
        proc.stdin.write(json.dumps(message) + "\n")
        proc.stdin.flush()

    collected: list[dict] = []
    try:
        while True:
            line = sink.get(timeout=30)
            if line is None:
                break
            line = line.strip()
            if not line:
                continue
            payload = json.loads(line)  # 任何非 JSON 输出都会在这里失败
            collected.append(payload)
            if payload.get("id") == 2:
                break
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:  # pragma: no cover
            proc.kill()

    ids = [item.get("id") for item in collected]
    assert 1 in ids and 2 in ids

    init = next(item for item in collected if item.get("id") == 1)
    assert init["result"]["serverInfo"]["name"] == "feijipan-mcp"

    listing = next(item for item in collected if item.get("id") == 2)
    names = {tool["name"] for tool in listing["result"]["tools"]}
    assert EXPECTED <= names
