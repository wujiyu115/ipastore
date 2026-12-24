"""Supervise the loopback-only Bot API process inside IPAStore."""
import asyncio
import os
import socket
import tempfile
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

import db

PORT = 8081
API = f"http://127.0.0.1:{PORT}"
_lock = asyncio.Lock()
_running = None
restart = asyncio.Event()


class ServerError(Exception):
    pass


def root():
    return db.data_dir() / "telegram"


def proxy_address(cfg):
    if not cfg["use_proxy"]:
        return ""
    address = db.get_setting("proxy_url")
    if not address:
        raise ServerError("请先在全局设置中填写代理地址")
    if urlsplit(address).scheme not in ("http", "socks5"):
        raise ServerError("Telegram 代理仅支持 HTTP CONNECT 或 SOCKS5")
    return address


def proxy_config(address):
    url = urlsplit(address)
    port = url.port or (1080 if url.scheme == "socks5" else 80)
    try:
        # Only a resolved IP goes into the ProxyChains file, never raw user input.
        ip = socket.getaddrinfo(url.hostname, port, type=socket.SOCK_STREAM)[0][4][0]
    except OSError:
        raise ServerError("无法解析 Telegram 代理地址") from None
    return ("strict_chain\nquiet_mode\nproxy_dns\ntcp_connect_time_out 8000\n"
            f"tcp_read_time_out 15000\n[ProxyList]\n{url.scheme} {ip} {port}\n")


async def stop(proc):
    if proc.returncode is None:
        with suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 10)
        except asyncio.TimeoutError:
            with suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()


@asynccontextmanager
async def serve(cfg, address):
    global _running
    async with _lock:
        # Never send the Bot Token to an unrelated service occupying the local port.
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", PORT))
            except OSError:
                raise ServerError(f"本机端口 {PORT} 不可用，请检查是否已有 Bot API 进程") from None
        folder = root().resolve()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        command = ["telegram-bot-api", "--local", "--http-ip-address=127.0.0.1", f"--http-port={PORT}",
                   f"--dir={folder}", f"--temp-dir={folder}"]
        env = {"PATH": os.environ["PATH"], "TELEGRAM_API_ID": cfg["api_id"], "TELEGRAM_API_HASH": cfg["api_hash"]}
        with tempfile.TemporaryDirectory(prefix="ipastore-bot-") as tmp:
            if address:
                path = Path(tmp) / "proxychains.conf"
                path.write_text(await asyncio.to_thread(proxy_config, address))
                command = ["proxychains4", "-q", "-f", str(path), *command]
            # Bot API diagnostics can contain tokens and file paths.
            proc = await asyncio.create_subprocess_exec(*command, env=env, stdout=asyncio.subprocess.DEVNULL,
                                                        stderr=asyncio.subprocess.DEVNULL)
            try:
                for _ in range(100):
                    await asyncio.sleep(0.1)
                    if proc.returncode is not None:
                        raise ServerError(f"Bot API 启动失败（退出码 {proc.returncode}），请检查端口和缓存目录")
                    try:
                        _, writer = await asyncio.open_connection("127.0.0.1", PORT)
                    except OSError:
                        continue
                    writer.close()
                    await writer.wait_closed()
                    if address and "libproxychains4.so" not in Path(f"/proc/{proc.pid}/maps").read_text():
                        raise ServerError("ProxyChains 加载失败，已停止 Bot API")
                    _running = (cfg["api_id"], cfg["api_hash"], address)
                    yield proc
                    return
                raise ServerError("本地 Bot API 启动超时")
            finally:
                _running = None
                await stop(proc)


@asynccontextmanager
async def test_connection(cfg):
    address = proxy_address(cfg)
    if _running:
        if _running != (cfg["api_id"], cfg["api_hash"], address):
            raise ServerError("运行中的服务配置不同，请先保存设置或停用机器人再测试")
        yield
    elif _lock.locked():
        raise ServerError("Bot API 正在启动或停止，请稍后重试")
    else:
        async with serve(cfg, address):
            yield
