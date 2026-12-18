# feijipan-kit 排错手册

## 一、错误码速查

| error_code | 含义 | 处理 |
| --- | --- | --- |
| `FJP_AUTH_REQUIRED` | 本地没有 token | 运行 `feijipan login` |
| `FJP_AUTH_EXPIRED` | 上游返回 `-2` / HTTP 401，token 失效 | 重新 `feijipan login`；若 auth.json 里存过账号密码会自动重登一次 |
| `FJP_UPSTREAM_ERROR` | 上游返回 `-1`，通常是临时故障 | 等几秒重试；持续失败则重新登录 |
| `FJP_FORBIDDEN` | 403，权限不足或触发风控 | 降低频率；确认该文件属于当前账号 |
| `FJP_READONLY` | `FJP_READONLY=true` 拦截写操作 | 关掉只读再执行 |
| `FJP_NOT_FOUND` | 路径/名称找不到 | `feijipan ls` 确认；改用 `id:xxx` |
| `FJP_AMBIGUOUS` | 同名多项 | 用 `id:xxx` 指定 |
| `FJP_NOT_A_FOLDER` | 把文件当目录用 | 检查路径层级 |
| `FJP_IS_FOLDER` | 对目录执行下载/重命名等文件操作 | 进入目录再指定文件 |
| `FJP_PLAYWRIGHT_MISSING` | 没装 playwright | `pip install "feijipan-kit[browser]"`，再 `playwright install msedge` |
| `FJP_BROWSER_LAUNCH_FAILED` | 浏览器起不来 | 装 Edge 或用 `--channel chrome`；Linux 无桌面时用 `--channel chromium` 并 `playwright install chromium` |
| `FJP_LOGIN_TIMEOUT` | 等登录超时 | 确认已在弹出的窗口里登录 www.feijipan.com；加大 `--timeout` |
| `FJP_LOGIN_CANCELLED` | 用户关了浏览器窗口 | 重跑 `feijipan login` |
| `FJP_UPLOAD_INIT_FAILED` | 分片初始化没拿到 uploadId | 多为区域域名不对：试 `FJP_UPLOAD_DOMAIN`；或改用表单上传（文件切到 <4MB） |
| `FJP_UPLOAD_HTTP_ERROR` | 七牛返回 4xx/5xx | 看 `payload`；token 过期就重跑一次上传 |
| `FJP_UPLOAD_UNCONFIRMED` | 文件已传但回执未确认 | 稍后 `feijipan ls` 复查，多数其实已入库 |
| `FJP_DOWNLOAD_URL_FAILED` | 取直链失败（非 302） | 重新登录；确认文件没被删除 |
| `FJP_DOWNLOAD_FAILED` | CDN 返回 4xx/5xx | 链接有时效，重取一次；大文件注意磁盘空间 |
| `FJP_FILE_MISSING` | 本地文件不存在 | 检查路径与引号 |
| `FJP_BAD_RESPONSE` | 上游返回非 JSON | 多半是被网关/代理拦截，换成直连网络 |

退出码：`0` 成功、`1` 失败、`2` 参数错误、`3` 需要登录、`4` 未找到、`5` 需要确认。

## 二、登录相关

**弹出浏览器后一直不成功**
1. 确认窗口里打开的是 `https://www.feijipan.com` 且已经登录（右上角出现用户名/头像）；
2. token 可能不在 localStorage 而在 cookie：脚本会一起扫，仍失败就 `feijipan discover` 看实际键名；
3. 页面停在验证码/滑块：人工完成即可，脚本每 2 秒轮询一次存储。

**提示登录成功但马上又失效**
- 网页端一个账号同时只允许有限设备：如果别处重新登录，旧 token 会被顶掉。重新 `login` 即可。
- 设备号（uuid）与 token 绑定：删了 `~/.feijipan/auth.json` 里的 `uuid` 后要重新登录。

**不想用密码登录接口**
- 默认就没有用它。`login_password()` 只是库里的可选兜底，官方对第三方登录有限制，容易封号。

## 三、上传相关

- 文件 ≤ 4MB 走七牛表单上传，> 4MB 走分片（4MB/片，5 并发）。分片失败会明确指出第几片。
- `mode: "instant"` 表示服务端已有同 md5 文件，没有真正传输，属正常。
- `upToken` 里的 `scope` 决定对象名；拿不到时按 `disk/年/月/日/账号/时间戳_大小_文件名` 兜底。
- 上传完成要等 `/ws/7n/results` 的 `status == 1/200`；实测真实上传成功后它也常回 `status: -1` 且不带 `fileId`，
  所以拿不到硬确认就立刻按文件名+大小回查一次，输出里的 `note` 会写「回执未确认（status=-1）」。
- `folderId` 传非法值服务端**不报错**，文件会静默落到根目录。因此本地要求 `folderId` 是数字 id：
  `--folder-id` 收到路径或 `id:xxx` 会先解析，库层遇到非数字直接抛 `FJP_BAD_ARGUMENT`。

## 四、分享相关

`/app/share/url` 的返回字段各版本不一致，`share_url` 是递归挖出来的（`shareUrl`/`shareLink`/`url`/`link`/`shortUrl`）。
挖不到时：

```bash
feijipan discover --timeout 120
# 在浏览器里手动建一次分享，然后看 ~/.feijipan/discover.json 里 /app/share/url 的 response_body
```

拿到真实字段后改 `client.py` 的 `extract_share_url` 键名列表，并补一条离线测试。

## 五、环境相关

**命令启动慢十几秒**
旧版本会走系统代理探测（`trust_env=True`）和每次重新解析 certifi 证书，已改为
`trust_env=False` + 复用 `ssl.create_default_context()`。如果你的环境必须走代理，
用 `HTTPS_PROXY` 无效——本工具直连，请在网络层（PAC/网关）放行 `*.feijipan.com` 与 `*.qiniup.com`。

**公司网络 / 沙箱拦截**
- 需要放行：`api.feijipan.com`、`www.feijipan.com`、`upload.qiniup.com`、CDN 下载域名。
- CodeBuddy 沙箱拦截子进程时，`icacls` 收紧 ACL 会失败但不影响功能（可用 `FJP_NO_ACL=1` 跳过）。

**Linux 服务器无桌面**
- `feijipan login` 不可用（没有浏览器）。在本地登录后把 `~/.feijipan/auth.json` 拷过去，
  或用 `client.import_token(token, uuid)` 导入；注意 IP 变化可能触发风控。

## 六、字段与单位

- 列表接口 `fileSize` 单位是 **KB**；`ls --json` 的 `size` 已是字节，`size_kb` 是原值。
- 公共 query 固定：`uuid/devCode/devType=6/devModel=chrome/devVersion=131/appVersion=/extra=2`，
  `timestamp` 是 `AES-128-ECB(ms)` 的 hex；`/app/*` 另加 `appToken`。
- **下载接口是例外：参数集里没有 `extra`**。带上 `extra=2` 会被判「参数有误」（`code -1`），`download_url()` 已剔除。
- `id:xxx` 没有路径可逐级查，用 `/app/record/file/list?folderId=0&fileId=<id>&page=1&limit=1` 探测类型：
  命中文件回一条带 `fileName` 的记录，目录回空列表（顺带拿到文件名，下载才不会丢扩展名）。
- 下载直链：`downloadId = AES("<fileId>|<userId>")`、`auth = AES("<fileId>|<ms>")`，都是 hex。
