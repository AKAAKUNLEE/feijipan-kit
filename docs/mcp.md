# MCP Server 接入

Server 名：`feijipan-mcp`，传输：stdio，工具前缀：`fjp_`。

## 客户端配置

### 通用 JSON（Claude Desktop / Cursor / CodeBuddy 等）

```json
{
  "mcpServers": {
    "feijipan": {
      "command": "python",
      "args": ["-m", "feijipan_kit.server"],
      "env": {
        "PYTHONIOENCODING": "utf-8",
        "FJP_DIR": "C:\\Users\\you\\.feijipan"
      }
    }
  }
}
```

- 用虚拟环境时把 `command` 换成该环境的 python 绝对路径。
- 装过 `feijipan-kit` 后 `feijipan-mcp` 就是入口，可简化为 `{"command": "feijipan-mcp"}`。
- 用 PyInstaller 单文件时直接指向可执行文件。

### Windows 路径注意

`FJP_DIR` 里写反斜杠要转义（`C:\\Users\\you\\.feijipan`），或者用正斜杠。
不写 `FJP_DIR` 时默认 `%USERPROFILE%\.feijipan`。

## 工具一览

| 工具 | 参数 | 返回要点 |
| --- | --- | --- |
| `fjp_status` | — | `logged_in`、`account`、`used`、`total`、`token`（脱敏） |
| `fjp_login` | `timeout=300`、`channel=""` | 打开浏览器；成功返回 `account`、`auth_path` |
| `fjp_logout` | — | `removed`：是否真的删掉了 auth.json |
| `fjp_quota` | — | `used`、`total` |
| `fjp_list` | `path=""`、`folder_id=""`、`keyword=""`、`all_pages=true` | `folder_id`、`count`、`items[]` |
| `fjp_mkdir` | `path` | `id`、`created` |
| `fjp_upload` | `local_path`、`path=""`、`folder_id=""`、`name=""` | `file_id`、`mode`(instant/form/multipart)、`size`、`md5` |
| `fjp_download` | `target=""`、`file_id=""`、`out_dir=""` | `path`、`size` |
| `fjp_rename` | `target`、`new_name`、`is_dir=false` | `id`、`name` |
| `fjp_move` | `targets[]`、`dest` | `moved_files`、`moved_folders`、`dest_id` |
| `fjp_delete` | `targets[]`、`confirm=false` | 未确认时返回预演；确认后 `deleted_files/folders` |
| `fjp_share` | `targets[]`、`days=7`、`code=""` | `share_url`、`raw` |
| `fjp_discover` | `timeout=120`、`out=""` | `path`、`requests`、`keys` |

`target` 支持 `/a/b` 路径或 `id:123456`；`folder_id` 优先于 `path`。

## 返回约定

成功：

```json
{"ok": true, "file_id": "123456", "name": "a.pdf", "size": 1048576, "mode": "form"}
```

失败（HTTP 层仍是成功的工具调用，不会抛异常）：

```json
{
  "error": {
    "error_code": "FJP_AUTH_EXPIRED",
    "code": -2,
    "message": "登录态已失效",
    "retryable": false,
    "http_status": 200,
    "hint": "登录态已失效：请重新运行 `feijipan login`。"
  }
}
```

`FJP_AUTH_REQUIRED` / `FJP_AUTH_EXPIRED` → 先 `fjp_login`；`FJP_NOT_FOUND` / `FJP_AMBIGUOUS`
→ 先 `fjp_list` 拿 id；`FJP_READONLY` → 关掉 `FJP_READONLY` 再重试。

## 典型对话流程

1. `fjp_status` → 未登录则 `fjp_login`
2. `fjp_list(path="/docs")` 确认目录与 id
3. `fjp_upload(local_path="...", path="/docs")` → 拿 `file_id`
4. `fjp_list` 回查，或 `fjp_share(targets=["id:<file_id>"], days=7)` 给链接
5. 删除前先 `fjp_delete(targets=[...])` 看预演，再 `confirm=true`

## 实现细节

- 每个工具把阻塞工作丢到线程（`asyncio.to_thread`），`fjp_login` 不会卡住事件循环；
- 每个工具调用新建一个 `FeijiClient` 并关闭，避免跨调用共享连接状态；
- stdout 只走 JSON-RPC，测试 `tests/test_stdio_smoke.py` 会校验「每行都是合法 JSON」；
- 上传/下载没有进度回调（MCP 没有进度通道），大文件请耐心等待或改用 CLI。

## 自检

```bash
python -m feijipan_kit.server <<'EOF'
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"t","version":"0"}}}
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
EOF
```

第一行返回 `serverInfo.name = "feijipan-mcp"`，第二行返回 13 个工具。
