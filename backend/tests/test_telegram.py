import asyncio
import json
from contextlib import closing, nullcontext

import httpx
import pytest

import db
import source
import telegram_bot as bot
import watcher
from helpers import make_ipa
from test_app import _client

TOKEN = '123456:' + 'a' * 32
CREDENTIALS = dict(api_id='1234567', api_hash='b' * 32, token=TOKEN)


@pytest.fixture
def receiver(tmp_path, monkeypatch):
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'db.sqlite'))
    monkeypatch.setenv('DATA_DIR', str(tmp_path / 'data'))
    db.init_db()
    cfg = bot.validate(dict(enabled=True, **CREDENTIALS, users='11,22', groups='-99', channels='-100'))
    db.set_setting('telegram', json.dumps(cfg))
    folder = bot.server.root() / TOKEN / 'documents'
    folder.mkdir(parents=True)
    calls = []

    async def fake(client, config, method, **params):
        calls.append((method, params))
        if method == 'getFile':
            return {'file_path': str(folder / params['file_id'])}

    monkeypatch.setattr(bot, 'call', fake)
    return cfg, folder, calls


def update(i, size=10, user=11, chat=11, name='example.IPA'):
    msg = {'chat': {'id': chat}, 'document': {'file_name': name, 'file_size': size,
           'file_id': f'{i}.ipa', 'file_unique_id': f'id-{i}'}}
    if user:
        msg['from'] = {'id': user}
    return {'update_id': i, 'message' if user else 'channel_post': msg}


def jobs():
    with closing(db.get_conn()) as conn:
        return [dict(r) for r in conn.execute('SELECT * FROM telegram_jobs ORDER BY id')]


def send(receiver, i, version='1.0', **kwargs):
    cfg, folder, _ = receiver
    path = make_ipa(folder / f'{i}.ipa', version=version)
    asyncio.run(bot.receive(None, cfg, update(i, path.stat().st_size, **kwargs)))
    asyncio.run(bot.process(None, cfg, jobs()[-1]))
    assert not path.exists()
    return jobs()[-1]


def decide(cfg, job, action, user=11, chat=11):
    query = {'from': {'id': user}, 'message': {'chat': {'id': chat}}, 'id': 'q',
             'data': bot.button_data(action, job['id'], job['base_key'])}
    asyncio.run(bot.callback(None, cfg, query))


def test_admin_config_and_test_do_not_leak_token(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    assert not c.get('/api/telegram').json()['enabled']
    for values in ({'users': ''}, {'groups': '11'}, {'users': 'name'}, {'channels': '22'},
                   {'max_mb': 5000}, {'token': 'bad/token'}, {'api_id': '-1'}, {'api_hash': 'xyz'},
                   {'use_proxy': True}, {'use_proxy': 'false'}):
        data = dict(enabled=True, users='11', **CREDENTIALS) | values
        assert c.put('/api/telegram', json=data).status_code == 400
    assert c.post('/api/telegram/restart').status_code == 400
    response = c.put('/api/telegram', json={**CREDENTIALS, 'enabled': True, 'users': '11，22'})
    assert response.json()['users'] == [11, 22] and TOKEN not in response.text
    assert c.post('/api/telegram/restart').status_code == 200
    assert c.put('/api/telegram', json={'token': '', 'api_hash': ''}).json()['api_hash_set']
    public = c.get('/api/telegram').text
    assert TOKEN not in public and CREDENTIALS['api_hash'] not in public
    assert bot.config()['token'] == TOKEN and bot.config()['api_hash'] == CREDENTIALS['api_hash']
    monkeypatch.setattr(bot.server, 'test_connection', lambda cfg: nullcontext())

    async def fail(*args, **kwargs):
        raise httpx.ConnectError('failed ' + TOKEN)

    monkeypatch.setattr(httpx.AsyncClient, 'post', fail)
    response = c.post('/api/telegram/test', json={})
    assert response.status_code == 502 and TOKEN not in response.text
    cleared = c.put('/api/telegram', json={'enabled': False, 'clear_token': True, 'clear_api_hash': True}).json()
    assert not cleared['token_set'] and not cleared['api_hash_set']
    remote = _client(tmp_path, monkeypatch, forwarded_for='8.8.8.8')
    assert remote.get('/api/telegram').status_code == 401
    assert remote.post('/api/telegram/test', json={}).status_code == 401


def test_notification_obeys_retry_after_and_redacts_url(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'tg.db'))
    db.init_db()
    cfg = bot.validate(dict(**CREDENTIALS, users='11', enabled=True))
    db.set_setting('telegram', json.dumps(cfg))
    calls = []

    async def wait(seconds):
        calls.append(seconds)

    def respond(request):
        calls.append(request.url.path.split('/')[-1])
        if len(calls) == 1:
            return httpx.Response(429, json={'ok': False, 'error_code': 429, 'parameters': {'retry_after': 3}})
        return httpx.Response(200, json={'ok': True, 'result': {}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            assert await bot.notify(client, cfg, 11, 'done')

    monkeypatch.setattr(bot.asyncio, 'sleep', wait)
    with caplog.at_level('INFO', logger='httpx'):
        asyncio.run(run())
    assert calls == ['sendMessage', 3, 'sendMessage']
    assert TOKEN not in caplog.text


def test_whitelist_and_keyword_before_download(receiver):
    cfg, _, calls = receiver
    cfg['keywords'] = 'demo,example'
    for msg in [update(1, user=33, chat=33), update(2, user=33, chat=-99), update(3, chat=-88),
                update(4, user=0, chat=-99), update(5, name='fake.ipa.zip'), update(6, name='other.ipa')]:
        asyncio.run(bot.receive(None, cfg, msg))
    assert not jobs() and not calls
    asyncio.run(bot.receive(None, cfg, update(7, size=4097 * bot.MB)))
    assert not jobs() and calls[-1][0] == 'sendMessage'
    for msg in [update(8, chat=-99), update(9, user=0, chat=-100), update(9, user=0, chat=-100)]:
        asyncio.run(bot.receive(None, cfg, msg))
    assert len(jobs()) == 2 and calls[-1][1]['chat_id'] == 11
    assert all(method != 'getFile' for method, _ in calls)


def test_telegram_ingest_duplicate_source_and_no_github_poll(receiver):
    cfg, folder, calls = receiver
    first = send(receiver, 1)
    assert first['state'] == 'done'
    app, = source.build_source('https://ipa.test')['apps']
    assert app['developerName'] == 'Telegram' and app['version'] == '1.0'
    assert watcher.poll_one() == 60
    asyncio.run(bot.receive(None, cfg, update(1) | {'update_id': 2}))
    assert len(jobs()) == 1 and '重复' in calls[-1][1]['text']
    with closing(db.get_conn()) as conn:
        saved = db.file_path(conn.execute('SELECT ipa_path FROM versions').fetchone()[0])
    (folder / '3.ipa').write_bytes(saved.read_bytes())
    asyncio.run(bot.receive(None, cfg, update(3, saved.stat().st_size)))
    asyncio.run(bot.process(None, cfg, jobs()[-1]))
    assert jobs()[-1]['state'] == 'skipped'
    assert send(receiver, 4, '2.0')['state'] == 'done'
    assert source.build_source('')['apps'][0]['version'] == '2.0'
    with pytest.raises(bot.IpaError, match='Telegram'):
        watcher.store_ipa(make_ipa(folder / 'manual.ipa'), {'ref': 'upload:1'})


def test_conflict_buttons_recheck_identity_and_current_version(receiver):
    cfg, _, calls = receiver
    send(receiver, 1, '2.0')
    older = send(receiver, 2, '1.0')
    assert older['state'] == 'waiting' and 'reply_markup' in calls[-1][1]
    decide(cfg, older, 'accept', user=22)
    decide(cfg, older, 'accept', chat=-99)
    assert jobs()[-1]['state'] == 'waiting'
    send(receiver, 3, '3.0')
    decide(cfg, older, 'accept')
    assert jobs()[1]['state'] == 'confirmed'
    asyncio.run(bot.process(None, cfg, jobs()[1]))
    assert jobs()[1]['state'] == 'waiting'
    decide(cfg, older, 'accept')
    assert jobs()[1]['state'] == 'waiting'
    decide(cfg, jobs()[1], 'skip')
    assert jobs()[1]['state'] == 'skipped' and not list(bot.inbox().glob('*.ipa'))
    different = send(receiver, 4, '4.0', user=22, chat=22)
    assert different['state'] == 'waiting'
    decide(cfg, different, 'accept', user=22, chat=22)
    asyncio.run(bot.process(None, cfg, jobs()[-1]))
    assert jobs()[-1]['state'] == 'done'
    assert source.build_source('')['apps'][0]['version'] == '4.0'


def test_conflict_expiry_and_tamper_check(receiver):
    cfg, _, _ = receiver
    send(receiver, 1, '2.0')
    older = send(receiver, 2, '1.0')
    decide(cfg, older, 'accept')
    (bot.inbox() / '2.ipa').write_bytes(b'changed')
    asyncio.run(bot.process(None, cfg, jobs()[1]))
    assert '变更' in jobs()[1]['detail']
    send(receiver, 3, '1.5')
    with closing(db.get_conn()) as conn, conn:
        conn.execute('UPDATE telegram_jobs SET updated_at=0')
    bot.expire_jobs()
    assert jobs()[2]['state'] == 'skipped' and not list(bot.inbox().glob('*.ipa'))
    assert source.build_source('')['apps'][0]['version'] == '2.0'


def test_untrusted_path_and_invalid_ipa_do_not_escape(receiver, tmp_path):
    cfg, folder, _ = receiver
    external = make_ipa(tmp_path / 'external.ipa')
    (folder / '1.ipa').symlink_to(external)
    asyncio.run(bot.receive(None, cfg, update(1, external.stat().st_size)))
    asyncio.run(bot.process(None, cfg, jobs()[0]))
    assert jobs()[0]['state'] == 'failed' and external.is_file()
    assert TOKEN not in str(bot.status())
    (folder / '2.ipa').write_bytes(b'bad')
    asyncio.run(bot.receive(None, cfg, update(2, 3)))
    asyncio.run(bot.process(None, cfg, jobs()[1]))
    assert jobs()[1]['state'] == 'failed'
    assert not list(bot.inbox().glob('*.ipa'))


def test_telegram_never_overwrites_other_sources(receiver):
    with closing(db.get_conn()) as conn, conn:
        conn.execute("INSERT INTO repos(repo,bundle_id) VALUES ('me/demo','com.demo.app')")
    assert 'GitHub' in send(receiver, 1)['detail']
    with closing(db.get_conn()) as conn, conn:
        conn.execute("UPDATE repos SET is_local=1,repo='local:com.demo.app'")
    assert '手动上传' in send(receiver, 2)['detail']
    assert all(j['state'] == 'failed' for j in jobs())


def test_revoked_user_and_failed_confirmation_do_not_publish(receiver, monkeypatch):
    cfg, _, _ = receiver
    send(receiver, 1, '2.0')
    original = bot.call

    async def refuse(client, config, method, **params):
        if 'reply_markup' in params:
            raise bot.BotError('blocked')
        return await original(client, config, method, **params)

    monkeypatch.setattr(bot, 'call', refuse)
    assert send(receiver, 2, '1.0')['state'] == 'failed'
    assert not list(bot.inbox().glob('*.ipa'))
    asyncio.run(bot.receive(None, cfg, update(3)))
    asyncio.run(bot.process(None, {**cfg, 'users': [22]}, jobs()[-1]))
    assert jobs()[-1]['state'] == 'skipped'
    assert source.build_source('')['apps'][0]['version'] == '2.0'


def test_poll_persists_offset_and_worker_resumes(receiver, monkeypatch):
    cfg, folder, _ = receiver
    path = make_ipa(folder / '7.ipa')
    original = bot.call
    offsets = []

    async def fake(client, config, method, **params):
        if method == 'getUpdates':
            offsets.append(params['offset'])
            if len(offsets) > 1:
                raise asyncio.CancelledError
            return [update(7, path.stat().st_size)]
        return await original(client, config, method, **params)

    monkeypatch.setattr(bot, 'call', fake)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(bot.poll(None))
    assert offsets == [0, 8]
    bot.mark(jobs()[0]['id'], 'working', 'downloading')

    async def stop(seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(bot.asyncio, 'sleep', stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(bot.worker(None))
    assert jobs()[0]['state'] == 'done'
