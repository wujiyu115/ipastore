import test from 'node:test';
import assert from 'node:assert/strict';
import { createHmac } from 'node:crypto';
import worker from './github-events.mjs';

const secret = 'test-only';
const build = { action: 'completed', workflow_run: { conclusion: 'success' },
  repository: { full_name: 'Me/Example', private: true }, sender: { login: 'private' } };
const release = { action: 'published', release: { draft: false }, repository: build.repository };
async function deliver(type, payload, { key = secret, body = JSON.stringify(payload), send, path = '/github' } = {}) {
  const signature = createHmac('sha256', key).update(body).digest('hex');
  const request = new Request('https://events.test' + path, { method: 'POST', body, headers: {
    'X-GitHub-Event': type, 'X-Hub-Signature-256': `sha256=${signature}`,
  }});
  const messages = [];
  const response = await worker.fetch(request, { GITHUB_OWNER: 'me', WEBHOOK_SECRET: secret,
    EVENTS: { send: send ?? ((...args) => messages.push(args)) } });
  return [response.status, messages];
}

test('verify raw bytes before accepting a ping or event', async () => {
  assert.deepEqual(await deliver('ping', {}), [200, []]);
  assert.deepEqual(await deliver('ping', {}, { key: 'invalid' }), [401, []]);
  assert.deepEqual(await deliver('workflow_run', build, { key: 'invalid' }), [401, []]);
  assert.deepEqual(await deliver('workflow_run', build, { body: '{' }), [400, []]);
  assert.deepEqual(await deliver('ping', {}, { path: '/' }), [404, []]);
});

test('deliver only the repo name for completed builds and visible releases', async () => {
  const result = [202, [['Me/Example', { contentType: 'text' }]]];
  assert.deepEqual(await deliver('workflow_run', build, { body: JSON.stringify(build, null, 2) }), result);
  assert.deepEqual(await deliver('release', release), result);
  assert.deepEqual(await deliver('release', { ...release, action: 'edited' }), result);
  await assert.rejects(deliver('release', release, { send: () => Promise.reject(Error('queue down')) }));
});

test('ignore unrelated owners, drafts, failed builds and other events', async () => {
  for (const [event, data] of [['push', build], ['workflow_run', { ...build, action: 'requested' }],
    ['workflow_run', { ...build, workflow_run: { conclusion: 'failure' } }],
    ['release', { ...release, release: { draft: true } }], ['release', { ...release, action: 'deleted' }],
    ['release', { ...release, repository: { full_name: 'other/secret' } }]]) {
    assert.deepEqual(await deliver(event, data), [204, []]);
  }
});
