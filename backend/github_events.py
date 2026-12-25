"""Pull repository names from Cloudflare Queues. GitHub remains the source of truth."""
import asyncio
import json
import os
import re
import time
from contextlib import closing

import httpx

import db

PULL_SECONDS = 20
# Match the account accepted by worker/wrangler.toml.
GITHUB_OWNER = os.getenv("GITHUB_OWNER", "wujiyu115").strip().lower()
DEFAULTS = {"enabled": False, "account_id": "", "queue_id": "", "token": ""}
changed = asyncio.Event()
pending = asyncio.Event()
_last_ok = 0
_error = ""


def config():
    return {**DEFAULTS, **json.loads(db.get_setting("github_events", "{}"))}


def healthy():
    return bool(_last_ok and not _error and time.time() - _last_ok < 3 * PULL_SECONDS)


def status():
    cfg = config()
    cfg["token_set"] = bool(cfg.pop("token"))
    return {**cfg, "owner": GITHUB_OWNER, "connected": healthy(), "last_ok": _last_ok, "error": _error}


def save(payload):
    global _last_ok, _error
    if not isinstance(payload, dict):
        raise ValueError("GitHub 事件设置格式错误")
    old = config()
    cfg = old.copy()
    for key, label in (("account_id", "Account ID"), ("queue_id", "Queue ID")):
        if key in payload:
            value = str(payload[key]).strip().lower()
            if value and not re.fullmatch(r"[0-9a-f]{32}", value):
                raise ValueError(f"Cloudflare {label} 应为 32 位十六进制字符串")
            cfg[key] = value
    if "enabled" in payload:
        if not isinstance(payload["enabled"], bool):
            raise ValueError("事件监听开关必须是布尔值")
        cfg["enabled"] = payload["enabled"]
    if payload.get("clear_token") is True:
        cfg["token"] = ""
    elif payload.get("token"):
        token = str(payload["token"]).strip()
        if not re.fullmatch(r"[!-~]{1,512}", token):
            raise ValueError("Cloudflare API Token 格式错误")
        cfg["token"] = token
    if cfg["enabled"] and not all(cfg.values()):
        raise ValueError("请填写 Cloudflare Account ID、Queue ID 和 API Token")
    if cfg == old:
        return
    with closing(db.get_conn()) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO settings(key,value) VALUES ('github_events',?)", (json.dumps(cfg),))
        if not cfg["enabled"] or any(cfg[k] != old[k] for k in ("account_id", "queue_id")):
            conn.execute("UPDATE repos SET event_at=0,event_pending=0 WHERE is_local=0")
    _last_ok, _error = 0, ""
    changed.set()


async def pull(client, cfg):
    base = (f"https://api.cloudflare.com/client/v4/accounts/{cfg['account_id']}"
            f"/queues/{cfg['queue_id']}/messages/")
    headers = {"Authorization": "Bearer " + cfg["token"]}

    async def post(method, body):
        response = await client.post(base + method, headers=headers, json=body)
        response.raise_for_status()
        data = response.json()
        if not data.get("success"):
            raise ValueError("Cloudflare rejected the request")
        return data["result"]

    result = await post("pull", {"batch_size": 50, "visibility_timeout_ms": 60000})
    messages = result["messages"]
    if not messages or cfg != config():
        return
    # Commit before ACK. A repeated delivery only marks the same repo dirty again.
    names = {m["body"].lower() for m in messages if isinstance(m.get("body"), str)}
    now = time.time()
    with closing(db.get_conn()) as conn, conn:
        conn.executemany("UPDATE repos SET event_at=?, event_pending=1 WHERE repo=? COLLATE NOCASE "
                         "AND enabled=1 AND is_local=0", ((now, name) for name in names))
    pending.set()
    await post("ack", {"acks": [{"lease_id": m["lease_id"]} for m in messages], "retries": []})


async def listen():
    global _last_ok, _error
    async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
        while True:
            changed.clear()
            cfg = config()
            if not cfg["enabled"]:
                await changed.wait()
                continue
            try:
                await pull(client, cfg)
                if changed.is_set():
                    continue
                _last_ok, _error = time.time(), ""
            except httpx.HTTPStatusError as exc:
                _error = f"Cloudflare HTTP {exc.response.status_code}，请检查队列、HTTP Pull 和 Token 权限"
            except Exception:
                _error = "无法读取 Cloudflare 队列，请检查网络和队列配置"
            try:
                await asyncio.wait_for(changed.wait(), 60 if _error else PULL_SECONDS)
            except asyncio.TimeoutError:
                pass
