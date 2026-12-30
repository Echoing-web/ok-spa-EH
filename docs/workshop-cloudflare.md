# 创意工坊服务（Cloudflare Workers）

仓库提供一套自托管的 Cloudflare Workers 版工坊服务，位于 `workshop_worker/`，与本地 `workshop_server` 共用同一套 `/api/v1` 协议。桌面端默认连接官方地址 `https://workshop.ok-spa.bond`；自建部署时把 `OK_SPA_WORKSHOP_URL` 指向自己的 HTTPS 地址即可，无需修改桌面端。官方[工坊网页](https://workshop.ok-spa.bond/)可公开浏览作品；GitHub 浏览器登录与桌面端配对流程见此文下节。

!!! warning "已验证范围"
    官方服务部署在 Cloudflare（D1 + KV），使用主域名 `https://workshop.ok-spa.bond`，不依赖在部分网络不可达的共享 `*.workers.dev` 子域；代码放在仓库中供自建使用，不要用命令行日志代替验收或自行复制线上凭据。验收范围见[创意工坊](workshop.md)。实际免费额度、国内网络连通性、TLS 与自定义域名的长期可用性请以实测为准。

## 架构与免费额度

- **Worker**：`workshop_worker/src/index.js` 及同目录模块，负责 HTTP 路由、账号会话、投稿审核、社区互动和输入校验。
- **D1**：保存账号、作品/版本元数据、投票、评论、举报等结构化数据，表结构在 `workshop_worker/schema.sql`。
- **R2 / KV**：保存插件包、战斗轴 JSON 和封面原始字节（键为 `content/<revision>` 与 `cover/<revision>`），避免把最大 8 MiB 的包放进 D1。账号已开通 R2 时优先使用 R2；若账号尚未在 Dashboard 开通 R2（API 返回 `10042`），部署脚本自动改用 Workers KV 命名空间 `ok-spa-workshop-blobs`（绑定名 `BLOB_KV`），免费额度约 10 万次读取/天、1000 次写入/天、1 GB 存储。之后在 Cloudflare Dashboard 开通 R2 并重新运行部署脚本，会自动切回 R2。
- **Secret / 变量**：`ADMIN_TOKEN` 是管理员接口令牌（`X-Admin-Token`）；`ALLOW_REGISTER` 可设为 `false` 关闭自助注册（在 `wrangler.toml` 的 `[vars]` 修改）；`GITHUB_CLIENT_ID` 与 `GITHUB_CLIENT_SECRET` 是 GitHub 浏览器 OAuth 配置，放在 Worker Secrets 中，不入库。
- 小规模社区通常能落在 Cloudflare 免费额度内：Workers 每天约 10 万次请求、D1 每天约 10 万行写入与 500 万行读取、R2 约 10 GB 存储且无出站流量费。超出额度或需要更高并发/CPU 时再考虑 Workers Paid（约 `$5/月`）。默认使用免费的 `*.workers.dev` 子域名；绑定自有域名需要先准备域名。额度以 Cloudflare 当前官方说明为准。

## 部署步骤

前置条件：Cloudflare 账号、Node.js 20 及以上版本（带 `npx`）。在仓库根目录执行：

```powershell
# 1. 浏览器登录并授权 Cloudflare（只需一次，令牌保存在本机 Wrangler 配置中）
npx wrangler login

# 2. 创建 D1/R2、初始化表结构、写入 ADMIN_TOKEN 并部署
node workshop_worker/scripts/deploy.mjs
```

`deploy.mjs` 会依次执行：

1. 检查 Wrangler 登录状态；
2. 当 `wrangler.toml` 的 `database_id` 仍是占位值时，创建 D1 数据库 `ok-spa-workshop`（亚太位置提示 `apac`），并把返回的 `database_id` 写回 `wrangler.toml`；
3. 创建 R2 存储桶 `ok-spa-workshop`；若账号尚未开通 R2，则自动创建或复用 KV 命名空间 `ok-spa-workshop-blobs` 作为文件存储；
4. 对远程 D1 执行 `workshop_worker/schema.sql`（建表语句可重复执行）；
5. 生成或读取 `configs/workshop-admin-token.txt`，通过 `wrangler secret put ADMIN_TOKEN` 写入 Secret（需要 Cloudflare 账号已验证邮箱）；
6. 执行 `wrangler deploy` 并输出 `https://ok-spa-workshop.<子域>.workers.dev` 地址。

部署完成后，在启动 ok-spa 的终端把服务地址指向自己的域名（客户端要求 HTTPS；默认官方地址无需设置）：

```powershell
$env:OK_SPA_WORKSHOP_URL = "https://ok-spa-workshop.<子域>.workers.dev"
```

如果 D1 数据库已经创建过但 `wrangler.toml` 仍是占位值，脚本会尝试用 `npx wrangler d1 list --json` 找到已有数据库；若仍失败，请手动把 `database_id` 填入 `wrangler.toml` 后重新运行脚本。

### 创建管理员账号

管理员可以通过投稿审核/举报处理接口管理社区。两种方式任选其一：

- **使用管理员令牌**：直接给请求加 `X-Admin-Token: <configs/workshop-admin-token.txt 中的令牌>`，适合脚本或临时操作。
- **创建管理员登录账号**（之后可在桌面端用该账号登录并审核）：

```powershell
$env:ADMIN_PASSWORD = "你的管理员密码"
node workshop_worker/scripts/create-admin.mjs admin --remote --display-name Admin
Remove-Item Env:ADMIN_PASSWORD
```

脚本用与 Worker 相同的 PBKDF2-HMAC-SHA256（100,000 次迭代，Workers Web Crypto 的上限）生成密码哈希，并执行 `wrangler d1 execute --remote`。已有同名账号会被更新为管理员并重设密码。

### 启用浏览器 GitHub 登录

Worker 在根路径 `/` 提供工坊网页，并支持桌面端「使用 GitHub 登录」的浏览器配对流程：桌面端生成随机 secret 并打开 `<origin>/#pair=<challenge>`，网页用 GitHub OAuth 登录后确认配对，桌面端轮询 `/api/v1/auth/poll` 拿到会话令牌。

1. 在 GitHub → Settings → Developer settings → OAuth Apps 新建应用：Homepage URL 填 `https://<工坊域名>`，Authorization callback URL 填 `https://<工坊域名>/api/v1/auth/github/callback`。
2. 写入 Worker Secrets（`GITHUB_CLIENT_ID` 与 `GITHUB_CLIENT_SECRET`）：

```powershell
npx wrangler secret put GITHUB_CLIENT_ID
npx wrangler secret put GITHUB_CLIENT_SECRET
```

3. 已有数据库需补列和配对表：

```sql
ALTER TABLE users ADD COLUMN github_id INTEGER;
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_github ON users(github_id) WHERE github_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS pairings (
    challenge TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires INTEGER NOT NULL
);
```

配置后 `/api/v1/meta` 的 `capabilities` 会带上 `github_login: true` 与 `pairing: true`，桌面端登录按钮切换为「使用 GitHub 登录」；仍可在「⋯ → 账号密码登录…」用密码登录管理员或本地账号。

提交新作品默认进入 `pending`，审核通过后才出现在公开目录：

```powershell
# 发布 SP-1 的第 1 版
curl.exe -X POST "https://ok-spa-workshop.<子域>.workers.dev/api/v1/admin/works/1/review" `
  -H "Content-Type: application/json" `
  -H "X-Admin-Token: <管理员令牌>" `
  -d "{\"revision\":1,\"action\":\"publish\"}"
```

`action` 可取 `publish`、`reject`（必须带 `reason`）或 `withdraw`（不带 `revision` 时下架全部已发布版本）。举报列表与处理接口为 `GET /api/v1/admin/reports` 与 `POST /api/v1/admin/reports/{id}`。

## 绑定自定义域名

1. 把域名接入 Cloudflare（DNS 托管在 Cloudflare）。
2. 在 Cloudflare Dashboard → Workers & Pages → `ok-spa-workshop` → Settings → Domains & Routes 添加 Custom Domain，例如 `workshop.example.com`。
3. 在客户端设置 `$env:OK_SPA_WORKSHOP_URL = "https://workshop.example.com"`。

如果主要用户在境内，Cloudflare 的连通性可能不如境内备案服务器；可以保留仓库自带的 `workshop_server` + 境内小 VPS 作为备选，客户端协议完全相同。

## 本地开发与测试

```powershell
# 运行 Worker 单元测试（使用 Node 内置 SQLite 模拟 D1，内存模拟 R2）
node --test workshop_worker/tests/worker.test.mjs

# 本地启动 Worker（Wrangler 本地模式）
npx wrangler d1 execute ok-spa-workshop --local --file workshop_worker/schema.sql
npx wrangler dev
```

本地 `wrangler dev` 默认监听 `http://127.0.0.1:8787`，客户端把它配置到 `OK_SPA_WORKSHOP_URL` 时允许回环 HTTP。

## 与自托管服务的边界

- 两套服务共用同一套 API v1 与校验规则：插件包按 ok-script 公共归档规则检查路径、符号链接、重复路径、大小、`manifest.json`、作品 ID、版本和入口模块；战斗轴按本地轴模型检查文本、行数、步骤与脚本指令。
- Worker 版的限流是 **isolate 内存内的尽力限流**（与全局状态不共享，实例重启或请求落到其他 isolate 时会重新计数）。需要严格的全局限流时，可配合 Cloudflare WAF / Rate Limiting 规则，或接受小规模社区的实测阈值。
- Worker 版没有网页投稿/管理界面，只提供 `/api/v1` 接口；桌面端工坊页可正常浏览、安装、登录、互动和投稿。
- 备份：结构化数据用 `npx wrangler d1 export ok-spa-workshop --remote --output workshop-backup.sql`；R2 文件可在 Cloudflare Dashboard 或使用 R2 API/CLI 导出。恢复前先停止写入并核对导出文件。
- 免费额度耗尽、PBKDF2 登录计算超过免费 Workers CPU 限制或出现其他平台限制时，Worker 会返回错误，客户端会保留已有目录并提示；此时可升级到 Workers Paid 或切回自托管服务。

## 相关文档

- [创意工坊](workshop.md)
- [创意工坊服务（自托管）](workshop-server.md)
