# CLI 使用手册

## 全局约定

```bash
feijipan [--json] <命令> [参数...]
feijipan <命令> --json          # 两种位置等价
feijipan --version
feijipan <命令> -h
```

- `--json`：输出单个 JSON 对象，成功为 `{"ok": true, ...}`，失败为
  `{"error": {"error_code": "...", "code": ..., "message": "...", "hint": "...", "retryable": bool}}`。
- 人类可读模式把结果打到 stdout，进度与提示打到 stderr，便于 `feijipan ls > list.txt`。
- 退出码：

| 码 | 含义 | 典型场景 |
| --- | --- | --- |
| 0 | 成功 | — |
| 1 | 失败 | 网络错误、上传失败、文件不存在 |
| 2 | 参数错误 | 少参数、未知命令 |
| 3 | 需要登录 | `FJP_AUTH_REQUIRED` / `FJP_AUTH_EXPIRED` |
| 4 | 未找到 | `FJP_NOT_FOUND` |
| 5 | 需要确认 | `rm` 没有 `--yes` |

## 目标写法

| 写法 | 例子 | 行为 |
| --- | --- | --- |
| 路径 | `/docs/2026/a.zip` | 从根逐级查找，末级可以是文件或目录 |
| 相对名 | `docs` | 在根目录下查找 |
| id | `id:123456` | 直接使用，不做查找（最稳） |

目的目录（`--to`、`mv` 的最后一项、`fjp_move` 的 `dest`）不存在时自动创建。

## 命令详解

### login / logout / status / quota

```bash
feijipan login --channel msedge --timeout 300
feijipan login --headless          # 仅调试：无头模式无法人工登录
feijipan logout
feijipan status --json
feijipan quota
```

`login` 会复用 `~/.feijipan/browser-profile`，所以第二次通常已经带着网页登录态，直接就能抓到 token。
浏览器窗口关掉即视为取消（退出码 1，`FJP_LOGIN_CANCELLED`）。

### ls

```bash
feijipan ls
feijipan ls /docs
feijipan ls /docs --keyword 2026
feijipan ls id:123456 --json
```

JSON：

```json
{
  "ok": true,
  "path": "/docs",
  "folder_id": "123456",
  "count": 2,
  "items": [
    {"id": "1", "name": "2026", "type": "folder", "size": 0, "size_kb": 0, "updated": "2026-01-01 10:00:00", "file_type": 2},
    {"id": "2", "name": "a.zip", "type": "file", "size": 2097152, "size_kb": 2048, "updated": "...", "file_type": 1}
  ]
}
```

### mkdir

```bash
feijipan mkdir /docs/2026/q1     # 逐级创建，已存在则复用
```

输出 `{"ok": true, "id": "…", "name": "/docs/2026/q1", "created": true}`。

### upload

```bash
feijipan upload ./a.pdf --to /docs
feijipan upload ./a.pdf --to /docs/2026 --mkdir
feijipan upload ./a.pdf ./b.pdf --folder-id 123456
feijipan upload ./a.pdf --folder-id 123456 --name renamed.pdf
```

- ≤ 4MB：七牛表单上传；> 4MB：4MB 分片、5 并发、带 `Content-MD5`。
- 服务端已有同 md5 文件时返回 `mode: "instant"`（秒传，未真正传输）。
- 进度打到 stderr，例如 `上传 45% (4.5 MB/10.0 MB)`。
- 结束后用 `ls` 回查 `file_id` 最稳妥。

### download

```bash
feijipan download /docs/a.zip --to ./downloads
feijipan download id:123456 --to .
```

只支持文件；目标是目录会报 `FJP_IS_FOLDER`。直链有时效，失败就重取一次。

### rename / mv / rm

```bash
feijipan rename /docs/a.zip b.zip
feijipan rename id:123456 docs2 --dir
feijipan mv /docs/a.zip /archive
feijipan mv /docs /archive          # 移动目录
feijipan rm /docs/a.zip --yes
feijipan rm id:123456 --yes         # id 形式默认按文件处理
```

`rm` 不带 `--yes` 时只做预演：打印将要删除的 id 并返回 5；交互终端下会询问一次。
删除进回收站，可在网页端恢复。

### share

```bash
feijipan share /docs --days 7
feijipan share /docs/a.zip --days 0 --code abcd
```

`days=0` 永久；`code` 留空为公开链接。返回里 `share_url` 是尽力解析的链接，解析不到时
`raw` 里保留接口原始响应，可配合 `discover` 校准。

### discover

```bash
feijipan discover --timeout 120
feijipan discover --out ./capture.json
```

打开浏览器并记录所有 `api.feijipan.com` 请求（method/url/status/请求体/响应体前 4000 字），
同时导出存储键值（含 token 的键已脱敏）。默认写到 `~/.feijipan/discover.json`。
在窗口里手动做一次「上传 / 分享」再关闭，就能拿到真实字段。

### serve

```bash
feijipan serve          # 等价 feijipan-mcp，stdio 传输
```

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `FJP_DIR` | `~/.feijipan` | 凭据与 profile 目录 |
| `FJP_API_BASE` | `https://api.feijipan.com` | 接口基址 |
| `FJP_SITE` | `https://www.feijipan.com` | Origin/Referer |
| `FJP_UPLOAD_DOMAIN` | `https://upload.qiniup.com` | 七牛上传域名 |
| `FJP_BUCKET` | `wpanstore` | 分片上传 bucket |
| `FJP_READONLY` | `false` | 只读模式，禁用所有写操作 |
| `FJP_TIMEOUT` | `30` | 单请求超时（秒） |
| `FJP_RETRIES` | `2` | 网络错误重试次数 |
| `FJP_BROWSER_CHANNEL` | `msedge` | 登录浏览器通道 |
| `FJP_NO_ACL` | 空 | 设为 `1` 跳过 ACL 收紧（受限环境/测试） |

也支持项目根目录 `.env`（见 `.env.example`），环境变量优先。

## 配方

**只读巡检**

```bash
FJP_READONLY=true feijipan ls /docs --json | jq '.items[] | select(.size > 104857600)'
```

**定期备份（脚本）**

```bash
#!/usr/bin/env bash
set -euo pipefail
feijipan status --json | grep -q '"logged_in": true' || feijipan login
feijipan upload ./backup-$(date +%F).tar.gz --to /backups --mkdir
feijipan ls /backups --json | jq -r '.items[] | "\(.updated)\t\(.name)"'
```

**在 CI 里用已保存的凭据**

把本地 `~/.feijipan/auth.json` 作为 secret 写入运行机的同一路径（或 `FJP_DIR` 指定目录）。
注意 IP 变化可能触发风控，不建议把个人 token 放进公共 CI。
