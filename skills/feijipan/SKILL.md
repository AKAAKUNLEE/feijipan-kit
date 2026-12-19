---
name: feijipan
description: 操作小飞机网盘（feijipan.com）：上传、下载、列目录、新建目录、重命名、移动、删除、分享链接、查容量。当用户提到「小飞机网盘」「feijipan」「把文件传到网盘」「从网盘下载」「生成网盘分享链接」时使用。走 feijipan-kit（CLI + MCP + Python 包三合一），登录一律用浏览器抓 token，禁止让用户把账号密码交给第三方。
---

# 小飞机网盘（feijipan.com）

## 工具位置（不要写死盘符）

同一份能力有三种入口，任选其一即可，**优先用已经装好的那个**：

| 形态 | 入口 | 说明 |
| --- | --- | --- |
| CLI | `feijipan <命令>` | 装好 `feijipan-kit`（Release wheel 或源码）后可用；等价 `python -m feijipan_kit` |
| MCP | 配置名 `feijipan`（serverInfo 自报 `feijipan-mcp`），工具 `fjp_*` | 已注册进 MCP 客户端时直接用工具，不必拼命令 |
| Python | `import feijipan_kit` | 需要嵌到自己脚本里时用 `FeijiClient` / `Uploader` |

源码目录里的相对位置（从仓库根算）：`feijipan_kit/`（包）、`skills/feijipan/`（本技能）。
不确定装在哪时：`python -c "import feijipan_kit, sys; print(feijipan_kit.__file__)"`。
数据目录固定在 `~/.feijipan/`（`FJP_DIR` 可改），里面只有 `auth.json` 与浏览器 profile。

## 先查状态，再动手

```bash
feijipan status          # 人类可读
feijipan status --json   # {"ok":true,"logged_in":true,"account":"...","used":...,"total":...}
```

- `logged_in: false` → 先让用户运行 `feijipan login`（会弹出本机 Edge，用户自己登录，
  成功后自动抓取 token 落盘）。**不要索取账号密码**，也不要用密码登录接口。
- `error_code: FJP_AUTH_EXPIRED` → token 过期，同样走 `feijipan login`。
- MCP 场景：先 `fjp_status`，未登录再 `fjp_login`（会阻塞到登录完成或超时）。

## 路径约定

所有命令的「目标」支持两种写法：

- **路径**：`/docs/2026/a.zip`，以 `/` 开头，从根目录逐级查找（只读操作）；
- **id**：`id:123456`，直接指定，最稳，适合名称有歧义或含特殊字符时。

`--to` / `fjp_mkdir` 这类「目的目录」不存在时，`mkdir`/`mv`/`upload --mkdir` 会自动创建。

## 标准流程

```bash
# 上传（>4MB 自动分片；同 md5 已存在会秒传）
feijipan upload ./report.pdf --to /docs --mkdir

# 看结果（fileId 是后续所有操作的锚点）
feijipan ls /docs --json

# 下载
feijipan download /docs/report.pdf --to ./downloads

# 重命名 / 移动 / 删除
feijipan rename /docs/report.pdf report-2026.pdf
feijipan mv /docs/report.pdf /archive
feijipan rm /docs/report.pdf --yes

# 分享（days=0 永久；code 留空为公开链接）
feijipan share /docs --days 7
```

MCP 对应工具：`fjp_upload` / `fjp_list` / `fjp_download` / `fjp_rename` / `fjp_move` /
`fjp_delete` / `fjp_share` / `fjp_mkdir` / `fjp_quota` / `fjp_status` / `fjp_login` /
`fjp_logout` / `fjp_discover`。全部返回 JSON 字符串，失败形如
`{"error":{"error_code":"FJP_AUTH_EXPIRED","message":"...","hint":"..."}}`。

## 硬约束

1. **删除必须确认**：CLI 要 `--yes`（没有就只做预演并退出码 5），MCP 要 `confirm=true`。
   删除是进回收站，但不要替用户做决定。
2. **只读模式**：环境变量 `FJP_READONLY=true` 时所有写操作直接报 `FJP_READONLY`，
   批量操作前建议先开它做一次预演。
3. **不要并发写同一个目录**：接口按 id 操作，重复上传会产生同名副本。
4. **fileSize 单位是 KB**：`ls --json` 里 `size` 已换算成字节，`size_kb` 是原始值，
   自己算容量时别再乘一次 1024。
5. **封号风险**：官方没有公开 API，且明确限制第三方登录。只走浏览器登录，
   不要高频轮询、不要批量注册式操作；每次会话开头一次 `status` 足够。
6. **token 只在本地**：`auth.json` 已被 ACL 收紧；输出一律脱敏（`abcd******wxyz`），
   不要把完整 token 写进日志、聊天记录或 issue。

## 排错

先看错误码再动手：`references/troubleshooting.md`（登录、上传、分享、下载、代理、沙箱逐条对应）。
字段对不上（分享链接解析不出来、上传回执异常）时跑：

```bash
feijipan discover --timeout 120   # 抓网页端真实请求，token 自动脱敏
```

结果落在 `~/.feijipan/discover.json`，用里面的 `response_body` 校准字段。

## 验收

一次改动/一次任务结束时自查：

- [ ] `feijipan status --json` 返回 `ok:true`
- [ ] 写操作后有 `ls` 回查（上传看 fileId、删除看列表里确实没了）
- [ ] 分享链接能打开（或明确告知用户「接口未返回链接，需人工在网页端确认」）
- [ ] 没有把 token、账号密码打印到输出里
