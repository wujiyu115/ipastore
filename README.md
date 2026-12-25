# IPA Store

支持手动上传 `.ipa` 和自动同步 GitHub Releases 附件或 Actions 产物，解析 Info.plist 和图标，生成 **轻松签（ESign）/ 全能签** 可直接导入的软件源 JSON。

## 源格式

轻松签和全能签使用同一种源格式（官方源样例：`https://esign.yyyue.xyz/app.json`、`https://qnq.nuosike.cn/appstore`）：

```json
{
  "name": "源名称",
  "identifier": "com.example.source",
  "sourceURL": "https://host/source.json",
  "sourceicon": "",
  "message": "公告",
  "apps": [
    {
      "name": "App 名",
      "bundleIdentifier": "com.example.app",
      "developerName": "开发者",
      "version": "1.0.0",
      "versionDate": "2026-12-20T12:00:00+08:00",
      "versionDescription": "更新时间：2026-12-20 12:05:00（北京时间）\n构建时间：2026-12-20 12:00:00（北京时间）\nBuild 45 · 提交：a2a0846",
      "downloadURL": "https://host/dl/<key>/App.ipa",
      "localizedDescription": "描述",
      "iconURL": "https://host/icon/<key>.png",
      "tintColor": "018084",
      "isLanZouCloud": 0,
      "size": 12345678,
      "type": 1
    }
  ]
}
```

导入方式（`<url>` 为 `https://host/source.json`）：

- 轻松签：`esign://addsource?url=<url>`，或软件内粘贴源地址
- 全能签：`nsk-sign://addsource?url=<url>`（备用 scheme `wnq-signtool://addsource?url=<url>`）

## 工作方式

- 后台可添加多个监听仓库（`owner/repo`），可选 `pattern`（逗号分隔的产物名关键字，默认 `ipa,ios`）。管理列表每页 10 项，可按来源（GitHub、Telegram、手动上传）、状态和关键词组合筛选。状态计数随来源和关键词更新。
- 在「设置」填写容器可访问的 HTTP、HTTPS 或 SOCKS5 代理地址（不含账号密码，SOCKS5 需指定端口），点击「测试连接」可在保存前验证 GitHub API 连通性。首次保存地址会为现有 GitHub 仓库开启代理，有地址时新增仓库默认开启。可在添加仓库时或应用详情中单独切换，之后更换地址会保留各仓库的选择。
- 轮询、手动刷新和产物下载使用同一仓库的代理设置，忽略容器的代理环境变量。代理失败或清空地址时，已开启代理的仓库会报错，已有 IPA 仍可下载。
- 在后台「上传 IPA」选择文件并上传。手动包按 Bundle ID 管理，复用版本保留设置，可停用或删除，不参与 GitHub 刷新。相同文件和已由 GitHub 或 Telegram 管理的 Bundle ID 会被拒绝。已启用的应用会立即加入同一个软件源。
- `versionDescription` 首行显示本地更新时间，Actions 包另列产物创建时间和提交短 SHA，Release 包另列附件更新时间和标签。手动上传的包只显示上传时间和可用的 Build 号。`versionDate` 优先使用 GitHub 产物时间，没有时使用本地更新时间，均为北京时间。
- 每次轮询比较最近 5 个 Release 的 `.ipa` 附件和成功构建的 Actions 产物，按时间取最新。
- Actions 按仓库从新到旧分页查询产物，每页 100 条，跳过过期和名称不匹配的项。只对可能更新的候选包查询构建状态，找到匹配的成功构建后停止。清理任务不会挤掉旧构建。
- 添加 GitHub 仓库后立即在后台检查一次，重启后会继续处理未完成的首次检查。未连接事件队列时，定时任务每次只查最久未检查的一个启用仓库。默认 30 分钟轮询一轮，10 个仓库约每 3 分钟查一个。下载耗时超过间隔时，下一次检查会顺延。
- 第一页命中已同步的产物且没有更新的候选包时，每仓库只需两次列表请求，无需再查构建详情或下载文件。手动全部刷新会复用连接。
- 服务在内存中按凭据和仓库缓存最近 64 组 Release 列表和 Actions 首页。后续通过 `ETag` 验证变化，GitHub 返回 `304` 时复用列表。需要翻页或跳过失败构建时，若首页、匹配规则和 Release 候选未变，最多复用 6 小时的筛选结果，到期前会按产物过期时间提前失效。仍在构建的候选包每轮复查。服务重启后重新建立缓存。
- 定时和手动刷新共用 GitHub API 请求间隔，至少相隔 1 秒。剩余额度不超过 5 次时暂停到额度重置。触发限流时遵守 `Retry-After`，缺少等待提示时至少暂停 60 秒。
- 发现新产物后下载、解析 `Info.plist`（Bundle ID / 名称 / 版本 / 图标），新版本另存为一个带独立 `download_key` 的文件，旧地址继续可下；超过「每个仓库保留版本数」（默认 3，可后台改）的旧版本连文件一起删。
- 私有项目：在后台设置里填 GitHub Token（需 `repo` 权限），API 与产物下载都会带 Token。
- 磁盘拆分：SQLite 在 `DB_PATH`（`/app/data/ipastore.db`，很小），IPA/图标缓存按 `DATA_DIR` 存（默认与 DB 同目录，可挂到不参与云备份的路径，例如 `/app/cache`）。
- 后台 `/api/*` 与页面：局域网直接访问；经反向代理访问（带 `X-Forwarded-For` 公网 IP）需 Basic Auth（用户名 `admin`，密码取 `IPASTORE_ADMIN_PASSWORD` 或首次生成的随机密码）。

## 开发

```bash
# 后端测试
cd backend && uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt
.venv/bin/python -m pytest tests/ -q

# 后端
cd backend && PORT=6101 .venv/bin/python run_prod.py

# 前端（dev 代理到 6101）
cd frontend && bun install && bun run dev
```

## GitHub App 事件通知（可选）

GitHub App → Cloudflare Worker → 专用 Queue ← IPAStore 主动拉取。NAS 不开放新端口，不用逐个修改项目 Hook 或 Actions 工作流。未配置时保持原有轮询。

1. 将 `worker/wrangler.toml` 中的 `GITHUB_OWNER` 和 IPAStore 容器的 `GITHUB_OWNER` 环境变量设为同一 GitHub 账号名（默认 `wujiyu115`）。使用已授权的 Wrangler 创建**独立队列**，启用 [HTTP Pull](https://developers.cloudflare.com/queues/configuration/pull-consumers/)，部署 Worker：

   ```bash
   cd worker
   npx wrangler@4 queues create ipastore-github-events
   npx wrangler@4 queues consumer http add ipastore-github-events
   npx wrangler@4 deploy
   npx wrangler@4 secret put WEBHOOK_SECRET
   ```

   使用密码管理器生成随机 Webhook Secret，交互式填入，勿写入代码或命令行。未配置密钥时 Worker 拒绝请求。
2. 在 [GitHub Apps](https://github.com/settings/apps/new) 新建私有 App。Webhook URL 填 `https://<Worker 域名>/github`，Secret 与上一步一致。仓库权限只读 Actions、Contents 和默认 Metadata，订阅 **Workflow run** 和 **Release**。安装到自己的账号；只授权所需仓库，或选择全部仓库以自动覆盖未来仓库（包括私有仓库）。无需生成 App 私钥。GitHub 的 Recent Deliveries 中 `ping` 返回 200 代表签名验证通过，不代表 NAS 已连通。
3. 创建仅限相应 Cloudflare 账户的 API Token，授予 Queues 读、写权限（确认消息需要写权限）。在 IPAStore「设置 → GitHub 事件通知」填写 Account ID、Queue ID（不是队列名）和 Token，启用并保存。Token 保存于 SQLite，后台不回显；不向 Worker 提供 GitHub Token 或 Cloudflare API Token。
4. 用一次成功构建或已发布 Release 的更新验证。Worker 只发送仓库全名（`text`），不转发提交、附件或下载链接。队列每 20 秒拉取一次，消息在 SQLite 标记后确认；同批事件按仓库合并。未监控、已停用及非 GitHub 条目不会触发下载。**不要共用其他业务的队列**，无关消息也会被确认。实际更新仍由原有 GitHub 客户端按匹配规则和代理设置执行。

队列正常时，`GITHUB_OWNER` 名下检查成功的仓库由事件触发同步，距上次检查满 24 小时再兜底检查，无需等到首条事件。其他账号的仓库、同步报错的仓库继续按常规间隔检查（默认 30 分钟）。队列断开或关闭后，所有仓库恢复常规轮询。

请在 GitHub App 中授权该账号下所有需要监控的仓库。未授权的同账号仓库也会采用 24 小时间隔，可能延迟发现新包。「队列已连接」仅表示 NAS 能拉取，不能检测 GitHub App 被卸载或 Worker 停止投递。应用详情中可查看检查方式和上次事件时间。

可运行 `node --test worker/github-events.test.mjs` 验证 Worker。

## Telegram 机器人收包（可选）

IPAStore 主动调用本地 [Telegram Bot API](https://core.telegram.org/bots/api#using-a-local-bot-api-server) 的 `getUpdates`。无需公网入口、Webhook 或个人账号会话。只处理机器人收到的新消息，无法扫描历史记录。第三方频道不能加入机器人时，可将允许转发的 IPA 转发到机器人私聊。

### 单容器部署和设置

IPAStore 镜像内置 `telegram-bot-api` 和 `proxychains-ng`。Unraid 直接更新原 IPAStore 模板的镜像，保留现有数据和缓存挂载，只需发布 6101。Bot API 仅监听容器内的 `127.0.0.1:8081`，随机器人启停，异常退出后自动重试。一个机器人只运行一个 IPAStore 实例，使用单个 Uvicorn worker。

1. 在 [@BotFather](https://t.me/BotFather) 通过 `/newbot` 创建专用机器人。在 [my.telegram.org/apps](https://my.telegram.org/apps) 获取 API ID 和 API Hash。已有机器人请先停止其他轮询并移除 Webhook，若曾使用云端 Bot API，请按[官方迁移说明](https://github.com/tdlib/telegram-bot-api#moving-a-bot-to-a-local-server)先在云端执行 `logOut`。
2. 需要代理时，在全局「设置」填写 `http://代理主机:端口` 或 `socks5://代理主机:端口`。Telegram 支持 HTTP CONNECT 和 SOCKS5，不支持 HTTPS 代理。全局测试连接检查 GitHub，可在 Telegram 面板单独测试机器人。
3. 打开 **Telegram**，填写 API ID、API Hash 和 Bot Token，按需勾选「使用代理」。该开关只对 Bot API 进程生效，GitHub 仍按每个仓库的开关选择。代理不可用时不会回退直连。
4. 点击「测试连接」通过本地服务调用 `getMe`。未启用时会临时启动服务，测试结束即停止。填写数字用户 ID 白名单，勾选启用后保存。每位用户先私聊机器人发送 `/start`，随后即可发送或转发 `.ipa` 文件。

API Hash 和 Bot Token 保存后不会回显，留空保留原值。凭据保存在 SQLite，Bot API 会话和下载缓存在 `DATA_DIR/telegram`，目录名可能包含 Token。请限制管理页面、目录及备份的访问权限。清除面板凭据不会销毁本地会话，泄露时请在 BotFather 撤销 Token。

- 群组需要同时填写负数群 ID 和发送者的用户 ID。要接收普通群文件，机器人需有读取群消息的权限，可使用管理员权限或在 BotFather 调整群隐私模式。
- 频道通过负数频道 ID 单独授权，机器人需能读取频道消息。频道会信任该频道的全部发帖人，只将反馈和确认按钮发给用户白名单第一人。只添加可信频道。
- 关键词匹配文件名和说明，多个词以逗号分隔，命中任一即可。默认单文件上限 2048 MB，可配置至 4096 MB。下载前检查空间并预留 512 MB，跨目录复制期间还需要容纳临时副本。
- 任务写入 SQLite，重启后恢复。面板展示最近 30 条任务。通过消息通知排队、下载、校验、入库或失败。`getFile` 不提供实时下载百分比。Telegram 暂存未取走的更新最长约 24 小时。
- `file_unique_id` 和 SHA-256 去重。同一来源的更高数字版本或构建号自动更新。版本相同、较低、无法比较或来源变化时，需在 Telegram 确认更新或忽略。确认更新会将收到的版本设为当前版本，仍按保留数量清理历史。未处理任务约 24 小时后过期并清理暂存包。
- 手动上传或 GitHub 管理的同一 Bundle ID 不会被机器人覆盖。停用 Telegram 应用后不再接收该应用的更新。请仅信任已核实的文件，解析成功不代表应用安全。

## 部署

Docker 镜像由 GitHub Actions 构建并推送到 `ghcr.io/wujiyu115/ipastore:latest`，数据保存在挂载的 `/app/data`（SQLite + ipa/图标缓存）。

```bash
docker run -d --name ipastore --restart unless-stopped \
  -p 6101:6101 \
  -v /mnt/user/appdata/ipastore/data:/app/data \
  -v /mnt/user/ipastore_cache:/app/cache \
  -e DATA_DIR=/app/cache \
  ghcr.io/wujiyu115/ipastore:latest
```
