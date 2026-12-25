// GitHub sends the signature over the exact request bytes, not re-serialized JSON.
async function verified(request, body, secret) {
  const signature = request.headers.get('X-Hub-Signature-256');
  if (!secret || !/^sha256=[a-f0-9]{64}$/.test(signature ?? '')) return false;
  const bytes = Uint8Array.from(signature.slice(7).match(/../g), hex => parseInt(hex, 16));
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(secret),
    { name: 'HMAC', hash: 'SHA-256' }, false, ['verify']);
  return crypto.subtle.verify('HMAC', key, bytes, body);
}

export default {
  async fetch(request, env) {
    if (new URL(request.url).pathname !== '/github') return new Response(null, { status: 404 });
    if (request.method !== 'POST') return new Response(null, { status: 405 });
    const body = await request.arrayBuffer();
    if (!await verified(request, body, env.WEBHOOK_SECRET)) return new Response(null, { status: 401 });
    const event = request.headers.get('X-GitHub-Event');
    if (event === 'ping') return new Response('pong');
    let payload;
    try { payload = JSON.parse(new TextDecoder().decode(body)); }
    catch { return new Response(null, { status: 400 }); }
    const repo = payload?.repository?.full_name;
    const build = event === 'workflow_run' && payload?.action === 'completed' &&
      payload.workflow_run?.conclusion === 'success';
    const release = event === 'release' && ['published', 'edited', 'released', 'prereleased', 'created'].includes(payload?.action)
      && payload.release?.draft === false;
    if ((!build && !release) || !env.GITHUB_OWNER || typeof repo !== 'string' ||
        !/^[\w-]+\/[\w.-]+$/.test(repo) || repo.split('/')[0].toLowerCase() !== env.GITHUB_OWNER.toLowerCase()) {
      return new Response(null, { status: 204 });
    }
    // Each queue message is just a repository name, never a URL, artifact or GitHub credential.
    await env.EVENTS.send(repo, { contentType: 'text' });
    return new Response(null, { status: 202 });
  },
};
