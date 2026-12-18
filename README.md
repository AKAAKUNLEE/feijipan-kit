# feijipan-kit

[![CI](https://github.com/AKAAKUNLEE/feijipan-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/AKAAKUNLEE/feijipan-kit/actions/workflows/ci.yml)

小飞机网盘（[feijipan.com](https://www.feijipan.com)）的 **CLI + MCP Server + Skill** 三合一工具：
上传、下载、列目录、新建目录、重命名、移动、删除、分享、查容量。

一份 Python 核心，三种用法：

| 形态 | 入口 | 适合谁 |
| --- | --- | --- |
| 命令行 | `feijipan <命令>` / `python -m feijipan_kit` | 终端、脚本、计划任务 |
| MCP Server | `feijipan-mcp`（13 个 `fjp_*` 工具） | CodeBuddy / Claude Desktop / Cursor 等 AI 客户端 |
| Skill | `skills/feijipan/SKILL.md` | 让 AI 知道「什么时候、按什么顺序」调用上面的工具 |

> **免责声明**
> 小飞机网盘**没有公开 API**，本项目是根据其网页端/客户端的实际请求实现的非官方客户端，
> 与官方无任何关系。官方对第三方登录有明确限制（OpenList 文档原文：
> 「小飞机网盘对第三方平台有登录限制，尝试登录极易封号」），因此本工具**只走浏览器登录**
> 抓取你自己会话里的 token，不保存、不上传账号密码，也不做批量注册/高频轮询。
> 接口随时可能变更或封禁，使用风险自负，请优先操作自己的备份数据。

## 功能

- ✅ 浏览器登录（复用本机 Edge/Chrome，登录后自动抓 token，含设备号 uuid）
- ✅ 列表 / 搜索 / 多级目录 / 路径解析（`/a/b` 或 `id:xxx`）
- ✅ 上传：≤4MB 表单上传，>4MB 4MB 分片 5 并发，支持 md5 秒传
- ✅ 下载：直链接口 → CDN 流式落盘
- ✅ 重命名、移动、删除（回收站）、创建分享链接
- ✅ 容量查询、只读模式、统一错误码、`--json` 输出
- ✅ MCP stdio server，所有工具返回结构化 JSON
- ✅ 离线测试 70 项（协议向量、翻页、错误映射、分片、CLI、stdio 冒烟）

## 环境要求

| 依赖 | 版本 | 说明 |
| --- | --- | --- |
| Python | ≥ 3.10 | 3.14 已实测 |
| httpx | ≥ 0.27 | HTTP |
| cryptography | ≥ 42 | AES-128-ECB 签名 |
| mcp | ≥ 1.2, < 2 | MCP Server |
| playwright | ≥ 1.45 | 仅浏览器登录需要（可选） |
| python-dotenv | ≥ 1.0 | 读 `.env`（可选） |

浏览器登录需要本机已安装 **Microsoft Edge**（默认 `channel=msedge`）或 Chrome。

## 安装

> 尚未发布到 PyPI，直接装 GitHub Release 里的 wheel（或用下面的源码方式）。

```bash
# 1) 只装 CLI + MCP
pip install https://github.com/AKAAKUNLEE/feijipan-kit/releases/download/v0.1.0/feijipan_kit-0.1.0-py3-none-any.whl

# 2) 需要浏览器登录，再装 playwright 与浏览器通道
pip install "feijipan-kit[browser] @ https://github.com/AKAAKUNLEE/feijipan-kit/releases/download/v0.1.0/feijipan_kit-0.1.0-py3-none-any.whl"
playwright install msedge      # 已有 Edge 可跳过；Linux 无桌面用 chromium

# 3) 源码方式（开发）
git clone https://github.com/AKAAKUNLEE/feijipan-kit.git
cd feijipan-kit && pip install -e ".[browser,dev]"
```

其他分发形态：

- **单文件可执行**：从 [Releases](https://github.com/AKAAKUNLEE/feijipan-kit/releases) 下载
  `feijipan-<os>-<arch>`（PyInstaller onefile），放进 PATH 即可当 `feijipan` 用。
  二进制里**不含 playwright**，`login` 仍需 pip 安装版；其余命令与 `serve` 都可用。
- **npm 薄封装**：`node npm/bin/feijipan-kit.js ls`（npm 包尚未发布；仓库里配置 `NPM_TOKEN`
  后流水线会自动发布）。优先调用 `FEIJIPAN_EXE`，其次 PATH 里的 `feijipan`，
  最后回退到 `python -m feijipan_kit`（需要本机 Python）。

## 快速开始

```bash
feijipan login                     # 弹出浏览器，登录后自动保存 token（5 分钟内）
feijipan status                    # 账号 / 容量 / 登录状态
feijipan ls                        # 根目录
feijipan mkdir /docs/2026          # 多级创建
feijipan upload ./report.pdf --to /docs/2026 --mkdir
feijipan ls /docs/2026 --json      # 拿 fileId
feijipan download /docs/2026/report.pdf --to ./downloads
feijipan share /docs/2026 --days 7 # 生成 7 天有效的分享链接
feijipan rm /docs/2026/report.pdf --yes
```

凭据与浏览器 profile 落在 `~/.feijipan/`（`FJP_DIR` 可改），`auth.json` 写入后自动收紧 ACL
（Windows `icacls`，POSIX `0600`），任何输出都会脱敏成 `abcd******wxyz`。

## 登录

```bash
feijipan login                     # 默认 Edge，等待 300 秒
feijipan login --channel chrome --timeout 600
feijipan logout                    # 清除本地登录态（不注销网页端）
```

脚本会打开 `https://www.feijipan.com`，每 2 秒扫一次 localStorage / sessionStorage / cookie，
把候选 token 拿去调 `/app/user/account/map` 验证，第一个通过的就落盘。**不需要把密码交给工具。**
库里保留的 `login_password()` 只是极端情况下的兜底，官方对第三方登录有限制，不建议用。

## CLI

| 命令 | 说明 |
| --- | --- |
| `feijipan login` | 浏览器登录并保存 token |
| `feijipan logout` | 清除本地登录态 |
| `feijipan status` | 登录状态 + 账号 + 容量 |
| `feijipan quota` | 容量占用 |
| `feijipan ls [路径]` | 列目录，`--keyword` 过滤 |
| `feijipan mkdir 路径` | 多级创建，已存在则复用 |
| `feijipan upload 文件...` | `--to 目录`、`--folder-id`、`--name`、`--mkdir` |
| `feijipan download 目标...` | `--to 本地目录` |
| `feijipan rename 目标 新名` | `--dir` 声明 id 是目录 |
| `feijipan mv 目标... 目的目录` | 目的目录不存在会自动创建 |
| `feijipan rm 目标... --yes` | 进回收站；没有 `--yes` 只做预演 |
| `feijipan share 目标...` | `--days`（0 永久）、`--code` 提取码 |
| `feijipan discover` | 抓网页端真实请求，校准字段（token 脱敏） |
| `feijipan serve` | 以 stdio 启动 MCP Server |

所有命令都支持 `--json`（可放在命令前或后），输出与 MCP 工具一致。
退出码：`0` 成功 / `1` 失败 / `2` 参数错误 / `3` 需要登录 / `4` 未找到 / `5` 需要确认。
完整用法与配方见 [docs/usage.md](docs/usage.md)。

## MCP 接入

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

装成可执行文件后也可以：

```json
{ "mcpServers": { "feijipan": { "command": "feijipan-mcp" } } }
```

13 个工具：

| 工具 | 说明 |
| --- | --- |
| `fjp_status` | 登录状态、账号、容量 |
| `fjp_login` / `fjp_logout` | 浏览器登录 / 清除登录态 |
| `fjp_list` | 列目录（`path`、`folder_id`、`keyword`） |
| `fjp_mkdir` | 创建多级目录 |
| `fjp_upload` | 上传本地文件 |
| `fjp_download` | 下载到本地目录 |
| `fjp_rename` / `fjp_move` | 重命名 / 移动 |
| `fjp_delete` | 删除，需 `confirm=true` |
| `fjp_share` | 创建分享链接 |
| `fjp_quota` | 容量 |
| `fjp_discover` | 抓接口（校准字段） |

工具细节与调用示例见 [docs/mcp.md](docs/mcp.md)。

## Skill

`skills/feijipan/` 是给 AI 用的操作手册：什么时候先 `status`、路径怎么写、删除怎么确认、
错误码怎么处理。把它放进你的 skills 目录（如 `~/.codebuddy/skills/feijipan/`）即可被自动加载。
排错清单在 `skills/feijipan/references/troubleshooting.md`。

## 目录结构

```
feijipan-kit/
├─ feijipan_kit/
│  ├─ crypto.py      AES-128-ECB 签名、下载参数
│  ├─ config.py      配置与凭据存储（ACL 收紧）
│  ├─ errors.py      统一错误码 + 可执行提示
│  ├─ client.py      协议层：公共 query、翻页、路径解析、分享、直链
│  ├─ transfer.py    七牛上传（表单/分片/秒传/回执）+ 流式下载
│  ├─ auth.py        浏览器登录抓 token、接口发现
│  ├─ server.py      FastMCP，13 个 fjp_* 工具
│  └─ cli.py         argparse 子命令 + 退出码
├─ skills/feijipan/  SKILL.md + references/troubleshooting.md
├─ tests/            70 项离线测试（MockTransport，零网络）
├─ docs/             usage / mcp / protocol
├─ npm/              npx 薄封装
└─ .github/workflows ci.yml + release.yml
```

## 协议实现说明

完整字段见 [docs/protocol.md](docs/protocol.md)，要点：

- 基址 `https://api.feijipan.com`；`/ws/*` 公开、`/app/*` 需 `appToken`。
- 每次请求都带 `uuid/devType=6/devModel=chrome/devVersion=131/extra=2`，
  `timestamp = hex(AES-128-ECB(str(ms), "dingHao-disk-app"))`。
- 列表返回的 **`fileSize` 单位是 KB**，`ls --json` 的 `size` 已换算成字节，`size_kb` 是原值。
- 上传：`/app/7n/getUpToken` → 表单或 4MB 分片 → `/ws/7n/results` 回执确认。
- 下载：`/ws/file/redirect` 302 到 CDN，`downloadId/auth` 由 `AES("<fileId>|<userId>")` 生成。
- 业务码：`200` 成功、`-2` 登录失效、`-1` 可重试。

## 开发与测试

```bash
pip install -e ".[browser,dev]"
pytest -q            # 70 passed，约 3 秒，全部离线
```

测试覆盖：AES 已知向量（用 openssl 独立核对）、翻页与单位换算、错误映射、token 失效重登、
网络重试、请求体、路径解析与歧义、上传三种模式（秒传/表单/分片）、回执兜底、直链下载、
CLI 退出码与确认保护、非 UTF-8 管道下的中文输出、MCP stdio `initialize` + `tools/list`
（同时校验 stdout 只有 JSON-RPC）。

## 发布

打标签即触发 `.github/workflows/release.yml`：

```bash
git tag -a v0.1.0 -m "feijipan-kit 0.1.0" && git push origin v0.1.0
```

流水线会先跑测试，然后产出 sdist + wheel、三平台 PyInstaller 单文件
（`feijipan-linux-x64` / `feijipan-windows-x64.exe` / `feijipan-macos-arm64`），
创建 GitHub Release；`npm publish` 需要仓库 secret `NPM_TOKEN`，未配置则自动跳过。

## 已知限制

- **分享链接字段**：`/app/share/url` 各版本返回不同，链接是递归挖出来的；挖不到时用
  `feijipan discover` 抓真实响应再补键名。
- **登录只在有桌面的机器上可行**：服务器场景请在本地登录后拷 `auth.json`，或用
  `FeijiClient.import_token()`。
- **不分片续传**：分片失败会整体重试，超大文件建议先压缩。
- **代理**：客户端 `trust_env=False` 直连，不读 `HTTPS_PROXY`；需要代理请在网络层放行。
- 接口属于逆向实现，上游改动会导致失败，欢迎提 issue 附 `discover` 输出（记得脱敏）。

## 参考与致谢

协议细节参考了这些开源实现，仅用于理解公开的网页接口：

- [AlistGo/alist](https://github.com/AlistGo/alist) `drivers/ilanzou`（蓝奏云/小飞机同族接口）
- [foxxorcat/mopan-sdk-go](https://github.com/foxxorcat/mopan-sdk-go)
- [wes-lin/netdrive-sdk](https://github.com/wes-lin/netdrive-sdk) `packages/ilanzou`

## License

[MIT](LICENSE) © 2026 AKAAKUNLEE
