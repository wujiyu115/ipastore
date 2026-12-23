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

- 后台可添加多个监听仓库（`owner/repo`），可选 `pattern`（逗号分隔的产物名关键字，默认 `ipa,ios`）。
- 在后台「上传 IPA」选择文件并上传。手动包按 Bundle ID 管理，复用版本保留设置，可停用或删除，不参与 GitHub 刷新。相同文件和已由 GitHub 管理的 Bundle ID 会被拒绝。已启用的应用会立即加入同一个软件源。
- `versionDescription` 首行显示本地更新时间，Actions 包另列产物创建时间和提交短 SHA，Release 包另列附件更新时间和标签。手动上传的包只显示上传时间和可用的 Build 号。`versionDate` 优先使用 GitHub 产物时间，没有时使用本地更新时间，均为北京时间。
- 每次轮询比较最近 5 个 Release 的 `.ipa` 附件和成功构建的 Actions 产物，按时间取最新。
- Actions 按仓库从新到旧分页查询产物，每页 100 条，跳过过期和名称不匹配的项。只对可能更新的候选包查询构建状态，找到匹配的成功构建后停止。清理任务不会挤掉旧构建。
- 定时任务每次只查最久未检查的一个启用仓库。默认 30 分钟轮询一轮，10 个仓库约每 3 分钟查一个。下载耗时超过间隔时，下一次检查会顺延。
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
