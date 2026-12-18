# 协议实现说明

小飞机网盘**没有公开 API**。本文记录的是本工具逆向网页端实际请求后落地的协议细节，
用于排错和二次开发；上游随时可能改动，字段以 `feijipan discover` 抓到的真实响应为准。

## 1. 传输层

| 项 | 值 |
| --- | --- |
| API 基址 | `https://api.feijipan.com`（`FJP_API_BASE` 可改） |
| 站点 Origin | `https://www.feijipan.com`（请求头 `Origin`/`Referer` 用） |
| 上传域名 | `https://upload.qiniup.com`（七牛，`FJP_UPLOAD_DOMAIN` 可改） |
| 上传 bucket | `wpanstore`（`FJP_BUCKET` 可改） |
| 方法 | 列表/容量走 `GET`，写操作走 `POST` + JSON body |
| 认证 | 公开接口 `/ws/*`；业务接口 `/app/*` 额外带 `appToken` |

请求头固定模拟浏览器：

```
User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) ... Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0
Accept: application/json, text/plain, */*
Origin: https://www.feijipan.com
Referer: https://www.feijipan.com/
Accept-Language: zh-CN,zh;q=0.9,en;q=0.8
```

客户端 `trust_env=False` 直连，不读 `HTTPS_PROXY`；SSL 用系统根证书（`ssl.create_default_context()`），
这样 Windows 企业根证书也能生效，且比每进程解析 certifi PEM 快约 10 倍。

## 2. 公共 query 与「伪签名」

每次请求都拼同一组 query：

| 参数 | 值 | 说明 |
| --- | --- | --- |
| `uuid` | 设备号 | 首次自动调 `/ws/getUuid` 获取并落盘 |
| `devCode` | 同 `uuid` | |
| `devType` | `6` | 设备类型（`FJP_DEV_TYPE`） |
| `devModel` | `chrome` | （`FJP_DEV_MODEL`） |
| `devVersion` | `131` | （`FJP_DEV_VERSION`） |
| `appVersion` | 空串 | |
| `timestamp` | AES 密文 | 见下 |
| `extra` | `2` | |
| `appToken` | token | 仅 `/app/*` |

`timestamp` 不是明文毫秒，而是：

```
timestamp = hex( AES-128-ECB( str(now_ms), key=b"dingHao-disk-app", PKCS7 ) )
```

ECB 无 IV、PKCS7 补齐到 16 字节倍数、输出小写 hex，所以同一明文永远是同一密文，
可以直接用固定向量做测试。用 openssl 独立核对：

```bash
printf '1700000000000' | openssl enc -aes-128-ecb -K 64696e6748616f2d6469736b2d617070 | xxd -p
# fff653ea6768a22eab8cea3d83a8693c
```

实现见 `feijipan_kit/crypto.py`（`aes_hex` / `sign_timestamp` / `download_params`）。

## 3. 响应包络与业务码

所有 JSON 接口统一返回：

```json
{"code": 200, "msg": "", "list": [], "map": {}}
```

- HTTP 200 且 `code == 200` 才算成功；HTTP 状态码本身不携带业务语义。
- 取数据时先看顶层键，再看 `data` 子对象（`client._first`），兼容不同版本结构。

| 业务码 | 含义 | 本工具 `error_code` | 处理 |
| --- | --- | --- | --- |
| `200` | 成功 | — | |
| `-1` | 上游临时失败 | `FJP_UPSTREAM_ERROR` | 标记 `retryable`，可重试 |
| `-2` | 登录态失效 | `FJP_AUTH_EXPIRED` | 有账号密码则自动重登一次，否则提示 `feijipan login` |
| `401` | 未授权 | `FJP_AUTH_EXPIRED` | 同上 |
| `403` | 无权限 / 风控 | `FJP_FORBIDDEN` | 停止重试，提示可能触发风控 |
| `404` | 不存在 | `FJP_NOT_FOUND` | 提示先 `ls` 确认 id |
| `500` | 服务端错误 | `FJP_SERVER_ERROR` | 稍后重试 |

错误统一抛 `FeijiError`，`to_dict()` 输出：

```json
{"error": {"error_code": "FJP_AUTH_EXPIRED", "code": -2, "message": "...",
           "retryable": false, "http_status": 200, "hint": "请重新运行 `feijipan login`"}}
```

网络层异常（DNS/超时/连接重置）重试 `FJP_RETRIES` 次（默认 2，间隔 0.5s/1s），
仍失败抛 `FJP_NETWORK_ERROR`（`retryable=true`）。

## 4. 账号与登录

### 4.1 浏览器登录（默认路径）

官方对第三方登录有明确限制（OpenList 文档：「小飞机网盘对第三方平台有登录限制，尝试登录极易封号」），
因此不发送账号密码，只读取用户自己会话里已经拿到的凭据：

1. Playwright 以持久化 profile（`~/.feijipan/browser-profile`）打开 `https://www.feijipan.com`，
   默认 `channel=msedge`，失败自动回退到内置 chromium；
2. 每 2 秒在**所有页面**上执行一次 JS，dump `localStorage` / `sessionStorage` / `document.cookie`；
3. 把存储拍平成 `local.<key>` / `session.<key>` / `cookie.<key>`，挑候选 token：
   - 键名精确匹配 `appToken / token / accessToken / app_token / userToken / user_token`；
   - 或键名**包含** `token`（大小写不敏感）；
   - 值是 JSON 时先解析，再取 `appToken / token / accessToken`（前端常把整份登录信息存成一个 JSON 串）；
   - 值长度 < 8 或重复的跳过；
4. 每个候选 token 调一次 `GET /app/user/account/map` 验证，返回 `account` 或 `userId` 即认为有效；
5. 第一个通过验证的落盘为 `auth.json`：`appToken / uuid / userId / account / source / obtained_at`。

`uuid` 优先从 `uuid / devCode / deviceId / devUuid` 取；取不到就由客户端自动调 `/ws/getUuid`。
关闭浏览器窗口即取消登录（`FJP_LOGIN_CANCELLED`），超时抛 `FJP_LOGIN_TIMEOUT`。

### 4.2 接口

| 接口 | 方法 | 认证 | 说明 |
| --- | --- | --- | --- |
| `/ws/getUuid` | GET | 否 | 取设备号，query 里 `uuid`/`devCode` 传空 |
| `/ws/login` | POST | 否 | body `{"loginName","loginPwd"}`，返回 `appToken`；**仅兜底** |
| `/app/user/account/map` | GET | 是 | 账号信息 + 容量，`map.userId / account / usedSize / totalSize` |

`usedSize / totalSize` 直接来自接口，单位以网页端显示为准，本工具不换算。

### 4.3 登录态续期

- `code == -2` 且 `auth.json` 里有 `username/password`（只有显式用密码登录才会存）→
  调 `/ws/login` 重登一次并重试原请求，且只重试一次，避免死循环；
- 否则直接抛 `FJP_AUTH_EXPIRED`，提示重新 `feijipan login`。

## 5. 目录与文件

### 5.1 列表与翻页

```
GET /app/record/file/list
  ?offset=1&limit=60&folderId=0&type=0   (+ 公共 query + appToken)
```

- `offset` 从 **1** 开始，`totalPage` 给总页数；`all_pages=true` 时逐页拉取（上限 200 页）。
- 条目字段：`fileType`（`2` = 目录）、`fileId`/`folderId`、`fileName`/`folderName`、
  `fileSize`、`updTime`。
- **`fileSize` 单位是 KB，不是字节**。`normalize_item` 统一换算：
  `size = fileSize * 1024`，原始值保留在 `size_kb`。
- 输出结构：

```json
{"id": "123", "name": "a.pdf", "type": "file", "size": 1048576,
 "size_kb": 1024, "updated": "2026-12-18 10:00:00", "file_type": 1}
```

### 5.2 路径解析

CLI/MCP 的 `target` 支持三种写法，统一在客户端解析：

| 写法 | 含义 |
| --- | --- |
| `/docs/2026/a.pdf` | 从根目录逐级按名字查找 |
| `a.pdf` | 根目录下的名字 |
| `id:123456` | 直接给 id，跳过查找（最快、无歧义） |

按名字查找时先精确匹配、再包含匹配；多个匹配抛 `FJP_AMBIGUOUS` 并列出 `名字(id:xxx)`，
提示改用 `id:`。目录不存在抛 `FJP_NOT_FOUND`，路径中间层是文件抛 `FJP_NOT_A_FOLDER`。
`mkdir_p` 逐级「有则复用、无则创建」，返回最末级 `folderId`。

### 5.3 写操作

| 接口 | body | 说明 |
| --- | --- | --- |
| `POST /app/file/folder/save` | `folderId`(父)、`folderName`、`folderDesc` | 建目录，返回 `list[0].id/folderId` |
| `POST /app/file/folder/edit` | `folderId`、`folderName`、`folderDesc` | 重命名/改描述目录 |
| `POST /app/file/edit` | `fileId`、`fileName`、`fileDesc` | 重命名文件 |
| `POST /app/file/folder/move` | `fileIds`、`folderIds`、`targetId` | 移动；文件/目录 id 分别放两个字段，另一个传空串 |
| `POST /app/file/delete` | `fileIds`、`folderIds`、`status=0` | 删除；`status=0` 进回收站 |

移动/删除都接受逗号分隔的多个 id。所有写操作先检查 `FJP_READONLY`，为真则抛 `FJP_READONLY`。

## 6. 上传（七牛）

三步，与网页端一致：

### 6.1 换凭证

```
POST /app/7n/getUpToken
{"fileName": "a.pdf", "fileSize": 1024, "folderId": "0",
 "md5": "<32位hex>", "fileId": "", "type": 1}
```

- `fileSize` 同样是 **KB**，向上取整且最小为 1（`max(1, ceil(size/1024))`）。
- 返回 `map.upToken`、`map.key`、`map.fileId`。
- `upToken == "-1"`（或为空）且带 `fileId` → **秒传**：服务端已有相同 md5 的文件，
  直接用这个 `fileId`，不再上传任何字节。
- `upToken` 形如 `base64url(json):sign`，json 里的 `scope` 是 `bucket:key`，
  客户端解析出 bucket/key；拿不到 key 时兜底 `disk/%Y/%m/%d/<account>/<ms>_<size>_<name>`。

### 6.2 传字节

小文件（≤ 4MB）走表单：

```
POST https://upload.qiniup.com/
form: token=<upToken>, key=<key>, fname=<文件名>, file=@本地文件
```

大文件走分片（七牛要求分片 ≥ 4MB，本工具固定 4MB、5 并发）：

```
POST {upload_domain}/buckets/{bucket}/objects/{base64url(key)}/uploads
     Authorization: UpToken <upToken>            → {"uploadId": "..."}
PUT  .../uploads/{uploadId}/{partNumber}          → ETag 头
     Content-MD5: base64(md5(分片))  Content-Type: application/octet-stream
POST .../uploads/{uploadId}                       → 合并
     {"parts": [{"partNumber": 1, "etag": "..."}], "fname": "a.pdf"}
```

分片失败整体重试（不做断点续传）。合并接口没返回 `uploadId` 时提示用
`FJP_UPLOAD_DOMAIN` 换区域域名。

### 6.3 回执确认

```
POST /ws/7n/results?tokenList=<upToken>&tokenTime=<AES 时间戳>
```

- 轮询最多 20 次（间隔 0.6s），`list[0].status == 1`（或 `200`）且带 `fileId` 才算入库；
- `status` 是其他非空值 → 立即失败，保留最后一次响应；
- 轮询结束仍未确认 → **按文件名回查目录**，取最新一条同名文件兜底；
- 仍找不到抛 `FJP_UPLOAD_UNCONFIRMED`（文件可能已上传，提示稍后 `ls` 复查）。

上传结果统一为：

```json
{"file_id": "123", "name": "a.pdf", "size": 1048576, "md5": "...",
 "folder_id": "0", "mode": "instant|form|multipart", "raw": {...}}
```

## 7. 下载

```
GET /ws/file/redirect
  ?enable=1&appToken=<token>&timestamp=<AES>&downloadId=<AES>&auth=<AES>
```

三个加密参数（都输出小写 hex）：

| 参数 | 明文 |
| --- | --- |
| `timestamp` | `str(now_ms)` |
| `downloadId` | `"<fileId>|<userId>"` |
| `auth` | `"<fileId>|<now_ms>"` |

- `userId` 缺失时先调 `/app/user/account/map` 回填，仍缺失抛 `FJP_NO_USER_ID`；
- 接口 **302** 到 CDN，取 `Location` 即为直链；非 3xx 时读 body 的 `msg` 报错；
- 下载用流式（256KB/块）写盘，`Content-Length` 用于进度，超时 600s。

> `auth` 的明文长度不固定（`fileId` 位数变化），PKCS7 补满整块时 hex 长度可能是 32 或 64，
> 这是正常的，测试只校验 `len % 32 == 0`。

## 8. 分享

```
POST /app/share/url
{"shareId": "", "fileIds": "1,2", "folderIds": "",
 "code": "", "amt": "", "term": 7,
 "showRecommend": 0, "showUpTime": 1, "showDownloads": 1,
 "showComments": 1, "showStars": 1, "showLikes": 1}
```

- `term` 是天数，`0` 表示永久；`code` 是提取码（空串表示无码）；
- 文件与目录 id 分别放 `fileIds` / `folderIds`，至少一个非空，否则 `FJP_BAD_ARGUMENT`；
- 返回字段名随版本变化（`shareUrl / shareLink / url / link / shortUrl`），
  客户端用 `extract_share_url` 递归挖第一个 `http` 开头的字符串；
- 挖不到时 `share_url` 为空串，`raw` 保留完整响应 —— 用 `feijipan discover` 抓真实响应补键名。

## 9. 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `FJP_DIR` | `~/.feijipan` | 凭据、浏览器 profile、discover 输出目录 |
| `FJP_API_BASE` | `https://api.feijipan.com` | API 基址 |
| `FJP_SITE` | `https://www.feijipan.com` | 站点（Origin/Referer） |
| `FJP_UPLOAD_DOMAIN` | `https://upload.qiniup.com` | 七牛上传域名（换区域时改） |
| `FJP_BUCKET` | `wpanstore` | 七牛 bucket |
| `FJP_DEV_TYPE` / `FJP_DEV_MODEL` / `FJP_DEV_VERSION` | `6` / `chrome` / `131` | 设备指纹 |
| `FJP_TIMEOUT` | `30` | 单请求超时（秒） |
| `FJP_RETRIES` | `2` | 网络错误重试次数 |
| `FJP_READONLY` | `false` | 只读模式，拦截所有写操作 |
| `FJP_BROWSER_CHANNEL` | `msedge` | 浏览器登录通道 |
| `FJP_NO_ACL` | 未设 | 设为 `1` 跳过 ACL 收紧（测试/受限环境） |

优先级：环境变量 > 项目根 `.env` > 默认值。凭据固定落 `auth.json`，写入后收紧 ACL
（Windows `icacls` 去掉继承、只留当前用户；POSIX `0600`），对外输出一律 `mask()` 脱敏。

## 10. 未确认项与排查

| 项 | 现状 | 怎么确认 |
| --- | --- | --- |
| 分享链接字段名 | 递归兜底，未固定 | `feijipan discover` 后看 `/app/share/url` 的 `response_body` |
| 网页端 token 存储键名 | 多键名 + 包含 `token` + JSON 值兜底 | `discover` 输出里的 `storage`（已脱敏） |
| 七牛 key 规则 | 优先用 `upToken.scope`，兜底自造路径 | 同上，看 `getUpToken` 的 `map.key` |
| 上传区域域名 | 默认 `upload.qiniup.com` | 上传报 `FJP_UPLOAD_INIT_FAILED` 时换域名 |
| 容量单位 | 原样透传 | 与网页端数字对比 |

`feijipan discover --timeout 120` 会打开浏览器记录所有 `feijipan.com` 的 `/ws/*` 与 `/app/*`
请求（方法、URL、请求体、响应前 4000 字符），token 已脱敏，输出到
`~/.feijipan/discover.json`。提 issue 时附上它（先自行检查有无隐私内容）。
