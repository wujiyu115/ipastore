import asyncio
import os
import socket
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

import db
import telegram_bot as bot
import telegram_server as server
from test_app import _client
from test_telegram import CREDENTIALS


def test_shared_proxy_and_telegram_switch(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    enabled = {**CREDENTIALS, 'users': '11', 'enabled': True, 'use_proxy': True}
    for address, expected in [('http://127.0.0.1:8887', 'http'), ('socks5://127.0.0.1:1080', 'socks5')]:
        assert c.put('/api/settings', json={'proxy_url': address}).status_code == 200
        assert c.put('/api/telegram', json=enabled).json()['use_proxy']
        assert server.proxy_address(bot.config()) == address
        config = server.proxy_config(address)
        assert 'strict_chain' in config and config.endswith(f"{expected} 127.0.0.1 {address.split(':')[-1]}\n")
    assert c.put('/api/settings', json={'proxy_url': 'socks5://bad'}).status_code == 400
    c.put('/api/settings', json={'proxy_url': 'https://127.0.0.1:8080'})
    with pytest.raises(server.ServerError, match='HTTP CONNECT'):
        server.proxy_address(bot.config())
    c.put('/api/settings', json={'proxy_url': ''})
    with pytest.raises(server.ServerError, match='代理地址'):
        server.proxy_address(bot.config())
    assert c.put('/api/telegram', json={'use_proxy': False}).status_code == 200
    assert not server.proxy_address(bot.config())


def test_occupied_port_refuses_to_send_token(monkeypatch):
    async def run():
        with socket.socket() as other:
            other.bind(('127.0.0.1', 0))
            other.listen()
            monkeypatch.setattr(server, 'PORT', other.getsockname()[1])
            with pytest.raises(server.ServerError, match='端口'):
                async with server.serve(CREDENTIALS, ''):
                    pytest.fail('unrelated server must not receive credentials')

    asyncio.run(run())


@pytest.mark.parametrize('proxied', [False, True])
def test_process_scope_readiness_and_cleanup(tmp_path, monkeypatch, proxied):
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('HTTPS_PROXY', 'http://inherited.invalid:8080')
    monkeypatch.setenv('PRIVATE_SECRET', 'never-pass-this')
    monkeypatch.setattr(server, '_lock', asyncio.Lock())
    commands = []
    address = 'http://127.0.0.1:8887' if proxied else ''

    class Child:
        pid = os.getpid()
        returncode = None

        def terminate(self):
            self.returncode = 0

        async def wait(self):
            return self.returncode

    child = Child()

    async def spawn(*command, env, **kwargs):
        commands.append(command)
        assert '--local' in command and '--http-ip-address=127.0.0.1' in command
        assert '--http-port=8081' in command and f'--dir={tmp_path}/telegram' in command
        assert env['TELEGRAM_API_HASH'] == CREDENTIALS['api_hash']
        assert env['TELEGRAM_API_ID'] == CREDENTIALS['api_id']
        assert 'HTTPS_PROXY' not in env and 'PRIVATE_SECRET' not in env
        assert CREDENTIALS['api_hash'] not in str(command) and CREDENTIALS['token'] not in str((command, env))
        if proxied:
            assert command[0] == 'proxychains4'
            assert 'http 127.0.0.1 8887' in Path(command[3]).read_text()
        else:
            assert command[0] == 'telegram-bot-api'
        return child

    class Writer:
        def close(self):
            pass

        async def wait_closed(self):
            pass

    async def ready(host, port):
        assert (host, port) == ('127.0.0.1', 8081)
        return None, Writer()

    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(asyncio, 'open_connection', ready)
    monkeypatch.setattr(server, 'proxy_address', lambda cfg: address)
    original = Path.read_text
    monkeypatch.setattr(Path, 'read_text', lambda p: 'libproxychains4.so' if p.name == 'maps' else original(p))

    async def run():
        async with server.serve(CREDENTIALS, address):
            async with server.test_connection(CREDENTIALS):
                assert len(commands) == 1
            with pytest.raises(server.ServerError):
                async with server.test_connection({**CREDENTIALS, 'api_id': '123'}):
                    pytest.fail('must not reuse different credentials')
        assert server._running is None and child.returncode == 0
        if proxied:
            assert not Path(commands[0][3]).exists()
            child.returncode = None
            monkeypatch.setattr(Path, 'read_text', original)
            with pytest.raises(server.ServerError, match='ProxyChains'):
                async with server.serve(CREDENTIALS, address):
                    pytest.fail('must stop when preload failed')
            assert child.returncode == 0

    asyncio.run(run())


def test_supervisor_stops_workers_on_exit_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'jobs.db'))
    db.init_db()
    cfg = bot.validate({**CREDENTIALS, 'users': '11', 'enabled': True})
    monkeypatch.setattr(server, 'restart', asyncio.Event())
    stopped = []

    async def wait_loop(client):
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(True)

    class Process:
        async def wait(self):
            if stopped:
                server.restart.set()
            return 1

    @asynccontextmanager
    async def serve(cfg, address):
        yield Process()

    monkeypatch.setattr(server, 'serve', serve)
    monkeypatch.setattr(bot, 'poll', wait_loop)
    monkeypatch.setattr(bot, 'worker', wait_loop)

    async def run():
        with pytest.raises(server.ServerError, match='异常退出'):
            await bot.supervise(cfg)
        assert len(stopped) == 2
        await bot.supervise(cfg)
        assert len(stopped) == 4

    asyncio.run(run())
