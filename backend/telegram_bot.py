"""Receive IPA documents from a private, local-mode Telegram Bot API server."""
import asyncio
import hashlib
import json
import logging
import re
import shutil
import time
from contextlib import closing
from pathlib import Path

import httpx

import db
import telegram_server as server
import watcher
from ipa import IpaError

API = server.API
MB = 1024 ** 2
# httpx logs the full request URL (including the Bot Token) at INFO.
logging.getLogger("httpx").addFilter(lambda record: f"{API}/bot" not in record.getMessage())
DEFAULTS = dict(enabled=False, token="", api_id="", api_hash="", use_proxy=False,
                users=[], groups=[], channels=[], keywords="", max_mb=2048)


class BotError(Exception):
    def __init__(self, message, retry=0):
        super().__init__(message)
        self.retry = retry


def config():
    return {**DEFAULTS, **json.loads(db.get_setting("telegram", "{}"))}


def validate(payload):
    cfg = config()
    if "api_id" in payload:
        cfg["api_id"] = str(payload["api_id"]).strip()
    if cfg["api_id"] and (not re.fullmatch(r"[1-9][0-9]{0,9}", cfg["api_id"]) or int(cfg["api_id"]) > 2147483647):
        raise ValueError("API ID 应为有效的正整数")
    if payload.get("clear_api_hash") is True:
        cfg["api_hash"] = ""
    elif payload.get("api_hash"):
        cfg["api_hash"] = str(payload["api_hash"]).strip()
    if cfg["api_hash"] and not re.fullmatch(r"[0-9a-fA-F]{32}", cfg["api_hash"]):
        raise ValueError("API Hash 应为 32 位十六进制字符串")
    if "use_proxy" in payload:
        if not isinstance(payload["use_proxy"], bool):
            raise ValueError("代理开关必须是布尔值")
        cfg["use_proxy"] = payload["use_proxy"]
    if payload.get("clear_token") is True:
        cfg["token"] = ""
    elif payload.get("token"):
        cfg["token"] = str(payload["token"]).strip()
    if cfg["token"] and not re.fullmatch(r"[1-9][0-9]{0,15}:[\w-]{20,100}", cfg["token"], re.ASCII):
        raise ValueError("Bot Token 格式错误")
    for key in ("users", "groups", "channels"):
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, list):
            value = ",".join(map(str, value))
        parts = re.split(r"[,，\s]+", str(value).strip())
        if any(not re.fullmatch(r"-?[1-9][0-9]{0,15}", x) or (int(x) > 0) != (key == "users") for x in parts if x):
            raise ValueError("用户 ID 应为正整数，群组和频道 ID 应为负整数")
        cfg[key] = list(dict.fromkeys(int(x) for x in parts if x))
    if "keywords" in payload:
        cfg["keywords"] = str(payload["keywords"]).strip()
    if "max_mb" in payload:
        if not str(payload["max_mb"]).isdigit() or not 1 <= int(payload["max_mb"]) <= 4096:
            raise ValueError("单文件上限为 1 到 4096 MB")
        cfg["max_mb"] = int(payload["max_mb"])
    if "enabled" in payload:
        cfg["enabled"] = payload["enabled"] is True
    if cfg["enabled"]:
        check_credentials(cfg)
        if not cfg["users"]:
            raise ValueError("启用前请填写用户 ID 白名单")
        server.proxy_address(cfg)
    return cfg


def check_credentials(cfg):
    if not (cfg["api_id"] and cfg["api_hash"] and cfg["token"]):
        raise ValueError("请填写 API ID、API Hash 和 Bot Token")


def status():
    cfg = config()
    cfg["token_set"] = bool(cfg.pop("token"))
    cfg["api_hash_set"] = bool(cfg.pop("api_hash"))
    with closing(db.get_conn()) as conn:
        jobs = conn.execute("SELECT id,filename,size,state,detail,updated_at FROM telegram_jobs ORDER BY id DESC LIMIT 30")
        return {**cfg, "status": db.get_setting("telegram_status") if cfg["enabled"] else "未启用",
                "jobs": [dict(r) for r in jobs]}


def bot_id(cfg):
    return int(cfg["token"].split(":")[0])


async def call(client, cfg, method, **params):
    # Never propagate httpx exceptions containing the token-bearing URL.
    timeout = {"getUpdates": 40, "getFile": 1800}.get(method, 12)
    try:
        response = await client.post(f"{API}/bot{cfg['token']}/{method}", json=params, timeout=timeout)
        data = response.json()
        if data["ok"]:
            return data["result"]
        code = data.get("error_code", response.status_code)
        message = {401: "Token 无效", 409: "请检查 webhook 或其他轮询进程", 429: "请求受限"}.get(code, "请求失败")
        raise BotError(f"Telegram {method} {code} · {message}", data.get("parameters", {}).get("retry_after", 0))
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        raise BotError(f"无法访问本地 Bot API（{method}），请检查网络和服务配置") from None


async def notify(client, cfg, chat_id, text, **extra):
    for attempt in range(2):
        try:
            await call(client, cfg, "sendMessage", chat_id=chat_id, text=text[:4000],
                       link_preview_options={"is_disabled": True}, **extra)
            return True
        except BotError as exc:
            if attempt or not exc.retry:
                return False
            await asyncio.sleep(exc.retry)
            if cfg != config():
                return False


def allowed(cfg, chat, user):
    if not user:
        return chat in cfg["channels"]
    return user in cfg["users"] and (chat == user or chat in cfg["groups"])


def inbox():
    folder = db.data_dir() / "tmp" / "telegram"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def mark(job_id, state, detail, key=""):
    with closing(db.get_conn()) as conn, conn:
        conn.execute("UPDATE telegram_jobs SET state=?,detail=?,base_key=?,updated_at=? WHERE id=?",
                     (state, detail, key, int(time.time()), job_id))


def button_data(action, job_id, key):
    revision = hashlib.sha256(key.encode()).hexdigest()[:16]
    return f"{action}:{job_id}:{revision}"


async def callback(client, cfg, query):
    user = query["from"]["id"]
    chat = query.get("message", {}).get("chat", {}).get("id")
    match = re.fullmatch(r"(accept|skip):(\d{1,18}):[0-9a-f]{16}", query.get("data", ""))
    if not match or user not in cfg["users"]:
        return
    action, job_id = match.groups()
    with closing(db.get_conn()) as conn, conn:
        job = conn.execute("SELECT * FROM telegram_jobs WHERE id=? AND bot_id=? AND state='waiting'",
                           (job_id, bot_id(cfg))).fetchone()
        if not job or not allowed(cfg, job["chat_id"], job["user_id"]):
            return
        if query["data"] != button_data(action, job["id"], job["base_key"]):
            return
        if job["user_id"]:
            if (user, chat) != (job["user_id"], job["chat_id"]):
                return
        elif user != cfg["users"][0] or chat != user:
            return
        state, text = ("confirmed", "已确认，等待入库") if action == "accept" else ("skipped", "已忽略")
        conn.execute("UPDATE telegram_jobs SET state=?,detail=?,updated_at=? WHERE id=? AND state='waiting'",
                     (state, text, int(time.time()), job_id))
    if action == "skip":
        (inbox() / f"{job['id']}.ipa").unlink(missing_ok=True)
    try:
        await call(client, cfg, "answerCallbackQuery", callback_query_id=query["id"], text=text)
    except BotError:
        pass


async def receive(client, cfg, update):
    if "callback_query" in update:
        await callback(client, cfg, update["callback_query"])
        return
    channel = "channel_post" in update
    msg = update.get("channel_post") or update.get("message") or {}
    if not msg.get("chat"):
        return
    chat = msg["chat"]["id"]
    user = 0 if channel else msg.get("from", {}).get("id")
    if not channel and (not user or msg.get("sender_chat") or msg["from"].get("is_bot")):
        return
    if not allowed(cfg, chat, user):
        return
    dest = chat if user else cfg["users"][0]
    doc = msg.get("document") or {}
    name = doc.get("file_name", "")
    if not name.lower().endswith(".ipa"):
        if not channel and msg.get("text", "").split("@", 1)[0] in ("/start", "/help"):
            await notify(client, cfg, dest, "请发送或转发 .ipa 文件。版本冲突时，请使用消息中的按钮确认。")
        return
    keywords = [k.strip().casefold() for k in re.split("[,，]", cfg["keywords"]) if k.strip()]
    if keywords and not any(k in (name + " " + msg.get("caption", "")).casefold() for k in keywords):
        return
    size = doc.get("file_size", 0)
    if not isinstance(size, int) or not 0 < size <= cfg["max_mb"] * MB:
        await notify(client, cfg, dest, f"文件大小未知或超过 {cfg['max_mb']} MB，已跳过")
        return
    origin = msg.get("forward_origin", {})
    origin_id = origin.get("chat", {}).get("id") or origin.get("sender_user", {}).get("id") or origin.get("sender_chat", {}).get("id")
    sender = f"{bot_id(cfg)}:{chat}:{user}:{origin_id or origin.get('sender_user_name', '')}"
    with closing(db.get_conn()) as conn, conn:
        duplicate = conn.execute(
            "SELECT 1 FROM telegram_jobs j WHERE bot_id=? AND unique_id=? AND "
            "(state IN ('queued','working','waiting','confirmed') OR (state='done' AND EXISTS "
            "(SELECT 1 FROM versions WHERE ref=j.digest)))", (bot_id(cfg), doc["file_unique_id"])).fetchone()
        if not duplicate:
            conn.execute("INSERT OR IGNORE INTO telegram_jobs(bot_id,update_id,chat_id,user_id,origin,file_id,unique_id,filename,size) "
                         "VALUES (?,?,?,?,?,?,?,?,?)", (bot_id(cfg), update["update_id"], chat, user, sender,
                         doc["file_id"], doc["file_unique_id"], name[:250], size))
    await notify(client, cfg, dest, f"{name[:200]} · " + ("重复文件，已跳过" if duplicate else "已加入下载队列"))


def check_space(path, required):
    if shutil.disk_usage(path).free < required + 512 * MB:
        raise IpaError("磁盘空间不足，需额外保留 512 MB")


def stage(cfg, job, remote, path):
    # Local Bot API paths contain the token. Only consume this bot's document cache.
    src = Path(remote)
    folders = [server.root().resolve() / token / "documents" for token in (cfg["token"], cfg["token"].replace(":", "~"))]
    if not src.is_absolute() or src.parent not in folders or src.resolve() != src:
        raise IpaError("Bot API 文件路径不匹配，请检查 Telegram 缓存目录")
    if not src.is_file() or src.stat().st_size != job["size"]:
        raise IpaError("Telegram 缓存文件不存在或大小不符")
    check_space(path.parent, job["size"])
    digest = hashlib.sha256()
    with src.open("rb") as file, path.open("wb") as out:
        while chunk := file.read(MB):
            digest.update(chunk)
            out.write(chunk)
    if path.stat().st_size != job["size"]:
        raise IpaError("文件复制不完整")
    src.unlink()
    return "telegram:" + digest.hexdigest()


async def process(client, cfg, job):
    dest = job["chat_id"] if job["user_id"] else cfg["users"][0]
    path = inbox() / f"{job['id']}.ipa"
    name = job["filename"]
    if not allowed(cfg, job["chat_id"], job["user_id"]) or job["size"] > cfg["max_mb"] * MB:
        mark(job["id"], "skipped", "授权或大小限制已更改")
        path.unlink(missing_ok=True)
        return
    try:
        mark(job["id"], "working", "下载中", job["base_key"])
        if job["digest"] and path.is_file():
            def verify():
                with path.open("rb") as staged:
                    return "telegram:" + hashlib.file_digest(staged, "sha256").hexdigest()
            ref = await asyncio.to_thread(verify)
            if ref != job["digest"]:
                raise IpaError("待确认文件已变更，请重新发送")
        else:
            if job["digest"]:
                raise IpaError("待确认文件已丢失，请重新发送")
            check_space(server.root(), job["size"])
            check_space(path.parent, job["size"] * (2 if server.root().stat().st_dev == path.parent.stat().st_dev else 1))
            await notify(client, cfg, dest, f"正在下载 {name} · {job['size'] / MB:.1f} MB")
            file = await call(client, cfg, "getFile", file_id=job["file_id"])
            mark(job["id"], "working", "校验文件中", job["base_key"])
            await notify(client, cfg, dest, f"{name} · 下载完成，正在校验并解析 IPA")
            ref = await asyncio.to_thread(stage, cfg, job, file.get("file_path", ""), path)
            with closing(db.get_conn()) as conn, conn:
                conn.execute("UPDATE telegram_jobs SET digest=? WHERE id=?", (ref, job["id"]))
        if config() != cfg:
            mark(job["id"], "queued", "配置已更新，等待重新检查", job["base_key"])
            return
        row = await asyncio.to_thread(watcher.store_ipa, path, {"ref": ref}, telegram_job=job)
        result = f"已入库 · {row['app_name'][:100]} {row['version'][:40]} ({row['build'][:40]})\n{row['bundle_id']} · {row['ipa_size']/MB:.1f} MB"
    except watcher.VersionConflict as exc:
        mark(job["id"], "waiting", str(exc), exc.key)
        buttons = [[{"text": label, "callback_data": button_data(action, job['id'], exc.key)} for label, action in
                    (("确认更新", "accept"), ("忽略", "skip"))]]
        if not await notify(client, cfg, dest, str(exc), reply_markup={"inline_keyboard": buttons}):
            mark(job["id"], "failed", "无法发送确认按钮，请先私聊机器人 /start，再重新发送文件")
            path.unlink(missing_ok=True)
        return
    except Exception as exc:
        result = str(exc) if isinstance(exc, (IpaError, BotError)) else "处理失败，请检查缓存目录权限和磁盘空间"
        state = "skipped" if result == "已上传过相同的 IPA 文件" else "failed"
        mark(job["id"], state, result)
        path.unlink(missing_ok=True)
    await notify(client, cfg, dest, f"{name}\n{result}")


async def poll(client):
    while True:
        cfg = config()
        if not cfg["enabled"]:
            await asyncio.sleep(3)
            continue
        key = f"telegram_offset_{bot_id(cfg)}"
        try:
            updates = await call(client, cfg, "getUpdates", offset=int(db.get_setting(key, "0")), timeout=20,
                                 allowed_updates=["message", "channel_post", "callback_query"])
            if cfg != config():
                continue
            if db.get_setting("telegram_status") != "监听中":
                db.set_setting("telegram_status", "监听中")
            for update in updates:
                if cfg != config():
                    break
                await receive(client, cfg, update)
                db.set_setting(key, str(update["update_id"] + 1))
        except BotError as exc:
            db.set_setting("telegram_status", str(exc))
            await asyncio.sleep(exc.retry or 5)
        except Exception:
            db.set_setting("telegram_status", "处理 Telegram 消息失败，稍后重试")
            await asyncio.sleep(5)


def expire_jobs():
    now = int(time.time())
    with closing(db.get_conn()) as conn, conn:
        stale = conn.execute("SELECT id FROM telegram_jobs WHERE state IN ('waiting','queued','confirmed') "
                             "AND updated_at < ?", (now - 86400,)).fetchall()
        for job in stale:
            (inbox() / f"{job['id']}.ipa").unlink(missing_ok=True)
            conn.execute("UPDATE telegram_jobs SET state='skipped',detail='任务已过期',updated_at=? WHERE id=?",
                         (now, job['id']))


async def worker(client):
    with closing(db.get_conn()) as conn, conn:
        conn.execute("UPDATE telegram_jobs SET state='queued' WHERE state='working'")
    cleanup_at = 0
    while True:
        if time.monotonic() >= cleanup_at:
            expire_jobs()
            cleanup_at = time.monotonic() + 600
        cfg = config()
        if cfg["enabled"]:
            with closing(db.get_conn()) as conn:
                job = conn.execute("SELECT * FROM telegram_jobs WHERE bot_id=? AND state IN ('queued','confirmed') "
                                   "ORDER BY id LIMIT 1", (bot_id(cfg),)).fetchone()
            if job:
                await process(client, cfg, job)
                continue
        await asyncio.sleep(2)


async def supervise(cfg):
    check_credentials(cfg)
    address = server.proxy_address(cfg)
    db.set_setting("telegram_status", "正在启动 Bot API")
    async with server.serve(cfg, address) as proc, httpx.AsyncClient(trust_env=False) as client:
        db.set_setting("telegram_status", "正在通过代理连接 Telegram" if address else "正在直连 Telegram")
        async with asyncio.TaskGroup() as tasks:
            loops = [tasks.create_task(poll(client)), tasks.create_task(worker(client))]
            exited = tasks.create_task(proc.wait())
            changed = tasks.create_task(server.restart.wait())
            await asyncio.wait((exited, changed), return_when=asyncio.FIRST_COMPLETED)
            for task in (*loops, exited, changed):
                task.cancel()
        if not server.restart.is_set():
            raise server.ServerError("Bot API 异常退出")


async def run():
    while True:
        server.restart.clear()
        try:
            cfg = config()
            if cfg["enabled"]:
                await supervise(cfg)
            else:
                expire_jobs()
                await asyncio.wait_for(server.restart.wait(), 600)
            continue
        except asyncio.TimeoutError:
            continue
        except (server.ServerError, ValueError) as exc:
            message = str(exc)
        except FileNotFoundError:
            message = "未找到 Bot API 或 ProxyChains，请检查镜像"
        except Exception:
            message = "Telegram 任务异常，请检查数据库和缓存目录权限"
        db.set_setting("telegram_status", message + "，5 秒后重试")
        try:
            await asyncio.wait_for(server.restart.wait(), 5)
        except asyncio.TimeoutError:
            pass
