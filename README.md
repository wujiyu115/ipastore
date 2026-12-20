# IPA Store

监听 GitHub 仓库构建出的 `.ipa`（GitHub Releases 附件或 Actions artifacts），自动解析 Info.plist / 图标，生成 **轻松签（ESign）/ 全能签** 可直接导入的软件源 JSON。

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
      "versionDescription": "Build 45",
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
- 每次轮询取最新的 Releases 中 `.ipa` 附件和成功的 Actions artifacts（zip 内的 `.ipa`），按时间取最新。
- 发现新产物后下载、解析 `Info.plist`（Bundle ID / 名称 / 版本 / 图标），替换本地缓存并更新源。
- 私有项目：在后台设置里填 GitHub Token（需 `repo` 权限），API 与产物下载都会带 Token。
- 下载地址是随机 `key` 的固定路径，签名软件无需鉴权即可下载；旧版本文件被覆盖，不堆积磁盘。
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
  ghcr.io/wujiyu115/ipastore:latest
```
