import asyncio
import json
import time
from contextlib import closing

import httpx
import pytest

import db
import github_events as events
import watcher
from github import GitHubRateLimit
from test_app import _client
from test_watcher import SyncGH, _artifact_zip


CFG = {'account_id': 'a' * 32, 'queue_id': 'b' * 32, 'token': 'secret-for-queue', 'enabled': True}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(events, 'GITHUB_OWNER', 'me')
    monkeypatch.setattr(events, 'pending', asyncio.Event())
    monkeypatch.setattr(events, 'changed', asyncio.Event())
    monkeypatch.setattr(events, '_last_ok', 0)
    monkeypatch.setattr(events, '_error', '')
    c = _client(tmp_path, monkeypatch)
    c.post('/api/repos', json={'repo': 'me/app'})
    return c


def row():
    with closing(db.get_conn()) as conn:
        return dict(conn.execute('SELECT * FROM repos WHERE repo=\'me/app\'').fetchone())


def test_settings_are_optional_and_never_return_queue_token(client):
    url = '/api/settings'
    assert not client.get(url).json()['github_events']['enabled']
    for bad in [{'queue_id': '../escape'}, {'token': 'bad\ntoken'}, {'account_id': ''}, {'enabled': 'true'}]:
        assert client.put(url, json={'github_events': CFG | bad}).status_code == 400
    r = client.put(url, json={'github_events': CFG})
    assert r.json()['github_events']['token_set'] and CFG['token'] not in r.text
    assert CFG['token'] not in client.get(url).text
    client.put(url, json={'github_events': {'token': ''}})
    assert events.config() == CFG
    watcher._update('me/app', event_pending=1, event_at=100)
    client.put(url, json={'github_events': {'enabled': False, 'clear_token': True}})
    assert not events.config()['token'] and not row()['event_pending'] and not row()['event_at']


def test_pull_commits_before_ack_coalesces_and_uses_existing_ingest(client, tmp_path):
    events.pending.clear()
    events.save(CFG)
    with closing(db.get_conn()) as conn, conn:
        conn.execute("INSERT INTO repos(repo,enabled) VALUES ('me/off',0)")
        conn.execute("INSERT INTO repos(repo,is_local) VALUES ('local:app',1),('telegram:demo',1)")
    names = ['Me/App', 'me/app', 'me/off', 'me/unknown', 'local:app', 'telegram:demo']
    requests = []

    def respond(request):
        assert request.headers['authorization'] == 'Bearer ' + CFG['token']
        assert request.url.host == 'api.cloudflare.com'
        assert request.url.path.startswith(f"/client/v4/accounts/{CFG['account_id']}/queues/{CFG['queue_id']}/messages/")
        method = request.url.path.split('/')[-1]
        requests.append(method)
        if method == 'pull':
            messages = [{'body': name, 'lease_id': str(i)} for i, name in enumerate(names)]
            return httpx.Response(200, json={'success': True, 'result': {'messages': messages}})
        assert row()['event_pending'] == 1
        assert json.loads(request.content)['acks'] == [{'lease_id': str(i)} for i in range(len(names))]
        return httpx.Response(200, json={'success': True, 'result': {'ackCount': len(names)}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as cf:
            await events.pull(cf, CFG)

    asyncio.run(run())
    assert requests == ['pull', 'ack'] and events.pending.is_set()
    assert [r['repo'] for r in client.get('/api/repos').json()['repos'] if r['event_pending']] == ['me/app']
    item = watcher.next_event()
    gh = SyncGH(_artifact_zip(tmp_path))
    watcher.sync_repo(item, gh, event=True)
    watcher.sync_repo(item, gh, event=True)
    assert watcher.next_event() is None and gh.download_calls == 1
    assert row()['event_at'] > 0 and row()['last_ref'] == 'artifact:2'
    assert client.get('/source.json').json()['apps'][0]['version'] == '9.9.9'


def test_event_during_download_and_rate_limit_survive(client, monkeypatch):
    watcher._update('me/app', event_pending=1, event_at=100)
    item = watcher.next_event()

    def rate_limit(*args):
        raise GitHubRateLimit(60)

    monkeypatch.setattr(watcher, '_sync_repo', rate_limit)
    with pytest.raises(GitHubRateLimit):
        watcher.sync_repo(item, event=True)
    assert row()['event_pending']
    monkeypatch.setattr(watcher, '_sync_repo', lambda *args: watcher._update('me/app', event_pending=1, event_at=200))
    watcher.sync_repo(item, event=True)
    assert row()['event_pending'] and row()['event_at'] == 200
    client.patch(f"/api/repos/{item['id']}", json={'enabled': False})
    monkeypatch.setattr(watcher, '_sync_repo', lambda *args: pytest.fail('disabled repo synced'))
    watcher.sync_repo(item, event=True)
    assert watcher.next_event() is None and not row()['event_at']


def test_new_repo_wakes_idle_worker_without_cloudflare(client, tmp_path, monkeypatch):
    client.delete(f"/api/repos/{row()['id']}")
    gh = SyncGH(_artifact_zip(tmp_path))
    monkeypatch.setattr(watcher, 'GitHub', lambda *args, **kwargs: gh)
    monkeypatch.setattr(gh, 'close', lambda: None, raising=False)

    async def run():
        task = asyncio.create_task(watcher.event_loop())
        try:
            await asyncio.sleep(0)
            assert not events.pending.is_set()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app), base_url='http://test') as api:
                result = await api.post('/api/repos', json={'repo': 'me/app'})
                assert result.status_code == 200
            while not row()['checked_at']:
                await asyncio.sleep(0.01)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(asyncio.wait_for(run(), 3))
    assert not row()['event_at'] and row()['last_ref'] == 'artifact:2'
    assert watcher.next_event() is None and gh.download_calls == 1


def test_first_check_survives_pause_and_restart(client):
    assert watcher.poll_one() == 60
    item = watcher.next_event()
    assert item['id'] == row()['id']
    events.pending.clear()
    client.patch(f"/api/repos/{item['id']}", json={'enabled': False})
    assert watcher.next_event() is None
    client.patch(f"/api/repos/{item['id']}", json={'enabled': True})
    assert events.pending.is_set()
    db.init_db()
    assert watcher.next_event()['id'] == item['id']


def test_daily_fallback_before_first_event_and_normal_retry_on_error(client, monkeypatch):
    events.save(CFG)
    names = []
    monkeypatch.setattr(watcher, 'sync_repo', lambda repo: names.append(repo['repo']))
    now = time.time()
    events._last_ok = now
    assert client.get('/api/settings').json()['github_events']['owner'] == 'me'
    with closing(db.get_conn()) as conn, conn:
        conn.execute("UPDATE repos SET repo='Me/app', checked_at=?", (now - 86300,))
    assert watcher.poll_one() == 60 and not names
    watcher._update('Me/app', checked_at=now - 86401)
    watcher.poll_one()
    assert names == ['Me/app']
    watcher._update('Me/app', checked_at=now - 1801, last_error='download failed')
    watcher.poll_one()
    assert names == ['Me/app', 'Me/app']


def test_queue_failure_preserves_local_work_and_falls_back(client, monkeypatch):
    events.save(CFG)
    names = []
    monkeypatch.setattr(watcher, 'sync_repo', lambda repo: names.append(repo['repo']))
    now = time.time()
    events._last_ok = now
    watcher._update('me/app', checked_at=now - 3600, event_at=now - 3600)
    assert watcher.poll_one() == 60 and not names
    watcher._update('me/app', checked_at=now - 86401)
    watcher.poll_one()
    assert names == ['me/app']
    watcher._update('me/app', checked_at=now - 3600)
    client.post('/api/repos', json={'repo': 'me-other/uncovered'})
    watcher._update('me-other/uncovered', checked_at=now - 1801, event_at=now - 3600)
    watcher.poll_one()
    assert names[-1] == 'me-other/uncovered'
    events._error = 'Cloudflare HTTP 403'
    watcher._update('me-other/uncovered', checked_at=now)
    watcher.poll_one()
    assert names[-1] == 'me/app'
    events._error = ''
    events._last_ok = now - 180
    assert not events.healthy()


def test_enable_without_restart_and_drop_back_to_polling(client, monkeypatch):
    calls = []

    async def run():
        first = asyncio.Event()
        failed = asyncio.Event()

        async def pull(cf, cfg):
            calls.append(cfg['token'])
            if len(calls) == 1:
                first.set()
                return
            failed.set()
            raise httpx.ConnectError('do not expose ' + cfg['token'])

        monkeypatch.setattr(events, 'pull', pull)
        task = asyncio.create_task(events.listen())
        try:
            await asyncio.sleep(0)
            assert not calls
            events.save(CFG)
            await asyncio.wait_for(first.wait(), 2)
            assert events.status()['connected']
            events.save({'token': 'replacement'})
            await asyncio.wait_for(failed.wait(), 2)
            status = events.status()
            assert not status['connected'] and 'replacement' not in str(status) and status['error']
            events.save({'enabled': False})
            assert calls == [CFG['token'], 'replacement']
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())


def test_failed_ack_still_leaves_work_in_sqlite(client):
    events.save(CFG)

    def respond(request):
        if request.url.path.endswith('/pull'):
            return httpx.Response(200, json={'success': True, 'result': {'messages': [{'body': 'me/app', 'lease_id': '1'}]}})
        return httpx.Response(503)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as cf:
            await events.pull(cf, CFG)

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(run())
    db.init_db()
    assert watcher.next_event()['id'] == row()['id']
