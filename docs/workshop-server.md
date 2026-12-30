# 创意工坊服务（自托管）

仓库自带一个可独立运行的轻量创意工坊服务（`workshop_server`），用于自托管插件目录、战斗轴数据作品与社区功能。它只依赖 Python 标准库与 SQLite，协议与客户端兼容（API v1），**不会随客户端自动启动**。客户端默认使用内置的官方 Cloudflare Workers 服务，把 `OK_SPA_WORKSHOP_URL` 指向本地服务即可改用它。

!!! warning "仅离线与回环测试，尚未部署公网验证"
    服务端、客户端与页面只通过本地回环服务、临时 SQLite 数据库和 Qt 离屏测试验证；没有部署到真实公网，也没有验证 HTTPS 反向代理、真实网络延迟、并发压力或真实 ok-spa 窗口里的完整点击流程。对公网开放前请自行完成安全与运维评估。

## 快速开始

在仓库根目录（源码运行环境）创建管理员账号并启动服务：

```powershell
.\.venv\Scripts\python.exe -m workshop_server create-user --db configs\workshop.db --username admin --admin
.\.venv\Scripts\python.exe -m workshop_server serve --db configs\workshop.db --host 127.0.0.1 --port 8787
```

`create-user` 默认交互式输入两次密码，也可用 `--password-stdin` 从标准输入读取；密码只保存为加盐哈希，不会写入日志。`serve` 默认只绑定 `127.0.0.1:8787`。

让客户端访问本机服务：

```powershell
$env:OK_SPA_WORKSHOP_URL = "http://127.0.0.1:8787"
```

客户端只接受 HTTPS，或本机回环 HTTP（`127.0.0.1` / `localhost`）。公网部署请把服务放在 HTTPS 反向代理之后，并保持服务只监听回环或受信内网地址；服务自身不终止 TLS。

## 审核、投诉与命令行

投稿默认进入待审核状态，需要管理员发布后才会出现在公开目录。可用命令行或管理员会话/管理员令牌处理：

```powershell
# 发布某个投稿修订；reject 必须提供 --reason
.\.venv\Scripts\python.exe -m workshop_server admin-review --db configs\workshop.db --number 1 --revision 1 --action publish
.\.venv\Scripts\python.exe -m workshop_server admin-review --db configs\workshop.db --number 1 --revision 1 --action reject --reason "说明不完整"
# 列出待处理举报，并驳回或移除被举报内容
.\.venv\Scripts\python.exe -m workshop_server list-reports --db configs\workshop.db
.\.venv\Scripts\python.exe -m workshop_server resolve-report --db configs\workshop.db --report 1 --action remove --note "违规"
```

`--admin-login` 可指定管理员账号；不指定时按本机数据库运维权限执行。HTTP 管理接口同时接受管理员登录会话，或请求头 `X-Admin-Token`（需在启动时通过 `--admin-token` 或环境变量 `OK_SPA_WORKSHOP_ADMIN_TOKEN` 配置；令牌不会打印到日志或启动输出）。`serve --no-register` 可关闭自助注册，账号改由 `create-user` 创建。

## 数据与持久化

- 默认数据库路径为 `configs/workshop.db`（可用 `--db` 修改），使用 SQLite WAL 模式、外键约束和较长的忙等待，适合本地小规模并发读写。
- 启动时在显式事务内原子迁移表结构并写入 `PRAGMA user_version`，中断不会留下半迁移状态。
- 投稿内容与封面直接以 BLOB 保存在数据库中，不在磁盘上按用户可控文件名落盘；`configs/workshop/` 是客户端保存登录令牌的目录，不是服务端数据目录。
- 账号密码以 PBKDF2-HMAC-SHA256（210,000 次迭代、16 字节随机盐）保存；登录令牌是 32 字节随机值的十六进制串，数据库只保存其 SHA-256 摘要。会话有效期 30 天；修改密码会撤销该账号全部会话，退出登录会撤销当前令牌。
- 备份时先停止服务再复制数据库文件（连同 WAL/SHM 若存在），或使用 SQLite 在线备份；不要在服务运行时只复制单个主库文件。

## 接口概览

所有响应为 JSON（封面与下载为原始字节），带 `Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、`Content-Security-Policy: default-src 'none'`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`；错误只返回简短分类与说明，不回显堆栈、密码或令牌。

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/v1/health` | 服务健康检查 |
| `GET /api/v1/meta` | 服务版本、API/Schema 版本、许可证清单、能力与限制 |
| `GET /api/v1/works` | 公开目录，支持 `q`、`category`、`sort`、`limit`（最多 150） |
| `GET /api/v1/works/{number}` | 作品详情与版本；作者/管理员可见未发布版本 |
| `GET /api/v1/download/{revision}` | 下载已发布修订并校验大小、状态与摘要 |
| `GET /api/v1/cover/{revision}` | 作品封面（PNG/JPEG/WebP） |
| `GET /api/v1/works/{number}/comments` | 评论列表（已删除评论不返回） |
| `GET /api/v1/authors/{login}` | 作者公开资料（不含密码、角色等敏感字段） |
| `POST /api/v1/auth/register`、`login`、`logout` | 注册、登录、退出登录 |
| `GET /api/v1/me`、`me/works`、`me/collections` | 当前账号、我的投稿、收藏/订阅/点赞列表 |
| `POST /api/v1/works` | 投稿新作品或新版本（先进入待审核） |
| `POST /api/v1/vote/{number}` | 点赞/收藏/订阅（0/1）或评分（0–5 星） |
| `POST /api/v1/works/{number}/comments`、`DELETE /api/v1/comments/{id}` | 发表评论、删除自己的评论（管理员可删任意评论） |
| `POST /api/v1/report` | 举报作品或评论 |
| `POST /api/v1/admin/works/{number}/review` | 发布、驳回或下架投稿 |
| `GET /api/v1/admin/reports`、`POST /api/v1/admin/reports/{id}` | 查看并处理举报（驳回或移除） |

## 校验、权限与限流

- 投稿只接受 `plugin/1`（`.zip`/`.okscript` 插件包，最多 8 MiB）与 `axis/1`（战斗轴 JSON 数据，最多 256 KiB）。插件包复用 ok-script 公共 `inspect_script_archive` 归档/路径/清单/入口校验；轴数据复用本地轴模型校验（文本 8000 字、120 行、200 步等）；封面只接受 PNG/JPEG/WebP magic 且不超过 256 KiB。
- 文本字段拒绝 `<`、`>`、NUL 与不可打印控制字符；请求 JSON 严格解析，拒绝重复键、`NaN`/`Infinity` 与非法 UTF-8；请求路径拒绝反斜杠、`..` 与百分号编码绕过。普通请求体上限 64 KiB，投稿请求上限 16 MiB，过大返回 413。
- 登录/注册/投稿/评论/投票/举报按来源 IP 或账号限流（默认：登录 20 次/分钟/IP、注册 10 次/小时/IP、投稿 20 次/小时/账号、评论 20 次/分钟/账号、投票 120 次/分钟/账号、举报 20 次/小时/账号）；超限返回 429 与等待秒数。
- 普通用户只能修改自己的投票/评论/投稿；删除他人评论、审核投稿、处理举报需要管理员权限。作者可删除自己的评论，管理员可删除任意评论或下架作品。
- 版本号必须严格高于该作品历史版本，且同一作品已有待审核版本时不能再次投稿；作者可用 `GET /api/v1/me` 与 `GET /api/v1/me/works` 查看自己的投稿状态与驳回/下架原因。

## 客户端协议与降级

- 客户端显式配置 `OK_SPA_WORKSHOP_URL` 后先请求 `/api/v1/meta` 做能力发现；旧服务不支持时自动忽略，仅保留兼容的目录/详情/下载功能。
- 仅 `GET` 对连接错误、超时与 502/503/504 做有界重试（默认 2 次，短暂退避）；`POST`/`DELETE` 不自动重试，避免重复投稿、重复评论或重复投票。
- 错误按 HTTP 状态分类为校验失败（400/422）、未登录（401）、无权限（403）、未找到（404）、冲突（409）、响应过大（413）、限流（429）、传输错误与其他协议/数据格式错误；未登录时写操作只提示，不发出请求；网络失败时页面保留已有目录并标记离线状态。
- 登录令牌在 Windows 上使用当前用户 DPAPI 加密保存到 `configs/workshop/<origin 摘要前 20 位>.bin`；其他平台使用仅当前用户可读的 0600 文件。密码只随登录/注册请求发送给配置的服务，不落盘、不写入日志；客户端日志与错误提示不包含令牌。

## 已知边界

- 尚未完成公网部署、HTTPS 反向代理、真实 TLS/代理/跨域与高并发压测；生产环境请自行评估并补充备份、监控与访问控制。
- 服务不发送邮件验证码，不提供找回密码的网页流程；管理员可用命令行创建账号或直接维护数据库。
- 仓库内没有部署脚本、Docker 镜像或系统服务安装器；需要时将 `python -m workshop_server serve ...` 交给现有进程管理器托管。
- 客户端与服务端的真实 ok-spa 窗口布局、弹窗点击、重启生效与默认 `ok_import` 路径仍只通过 Qt 离屏/回环测试覆盖，未使用游戏键鼠或项目 MCP 在真实窗口中验收。

## 相关文档

- [创意工坊](workshop.md)
- [创意工坊服务（Cloudflare Workers）](workshop-cloudflare.md)
- [设置与配置](configuration.md)
