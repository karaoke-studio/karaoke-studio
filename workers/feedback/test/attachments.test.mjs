import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash, generateKeyPairSync } from 'node:crypto';
import { createWorker } from '../src/worker.mjs';
import { parseUpload } from '../src/attachment-files.mjs';

// workerd provides a native fixed-length stream. Model its length check in Node.
globalThis.FixedLengthStream = class extends TransformStream {
  constructor(size) {
    super({
      transform(chunk, out) {
        if ((size -= chunk.length) < 0) throw new Error('overflow');
        out.enqueue(chunk);
      },
      flush() { if (size) throw new Error('underflow'); },
    });
  }
};

const base = 'https://feedback.lin-k.top';
const batch = '/v1/feedback/attachments';
const secret = generateKeyPairSync('rsa', { modulusLength: 2048 }).privateKey
  .export({ type: 'pkcs1', format: 'pem' }).toString();
const storage = '/repos/karaoke-studio/feedback-attachments';
const app = 'lin-k-feedback-attachments';
const zip = Buffer.from('PK\x03\x04hello test zip');
const mp4 = Buffer.from('\x00\x00\x00\x18ftypisomdemo');
const sha = data => createHash('sha256').update(data).digest('hex');
const describe = (data, type) => ({ size: data.length, type, sha256: sha(data) });
const sample = describe(zip, 'application/zip');
const manifest = { project: 'lin-k', attachmentConsent: true, turnstileToken: 'response', files: [sample] };
const feedback = { project: 'lin-k', type: 'bug', title: 'Sample', description: 'Unexpected UI issue', publicContact: '小林', publicConsent: true };
const good = { success: true, hostname: 'feedback.lin-k.top', action: 'feedback' };
const limiter = { limit: async () => ({ success: true }) };
const ok = data => Response.json(data);
const created = data => Response.json(data, { status: 201 });
const fail = status => Response.json({ detail: 'NEVER EXPOSE THIS' }, { status });
const deleted = () => new Response(null, { status: 204 });

function setup() {
  const env = {
    GITHUB_APP_CLIENT_ID: 'issue', GITHUB_APP_PRIVATE_KEY: secret,
    ATTACHMENTS_APP_CLIENT_ID: 'upload', ATTACHMENTS_APP_PRIVATE_KEY: secret,
    TURNSTILE_SECRET_KEY: 'private', REQUEST_LIMIT: limiter, SUBMIT_LIMIT: limiter,
  };
  const state = { calls: [], releases: [], posts: [], verified: 0, private: true, challenge: good };
  const send = async (url, init) => {
    const { hostname, pathname, searchParams } = new URL(url);
    const { headers, method, body } = init;
    assert.equal(init.redirect, 'error');
    state.calls.push([hostname, method, pathname]);
    if (hostname === 'challenges.cloudflare.com') {
      state.verified++;
      assert.equal(body.get('response'), 'response');
      return ok(state.challenge);
    }
    const token = headers.Authorization.slice(7);
    const uploading = pathname.startsWith(storage + '/') || pathname === storage || pathname.startsWith('/app/installations/1/');
    const bot = uploading ? app : 'issues';
    const permissions = uploading ? { contents: 'write' } : { issues: 'write' };
    const id = uploading ? 1516130754 : 1209503555;
    if (pathname.endsWith('/installation') || pathname.endsWith('/access_tokens')) {
      const claims = JSON.parse(Buffer.from(token.split('.')[1], 'base64url'));
      assert.equal(claims.iss, uploading ? 'upload' : 'issue');
      if (pathname.endsWith('/installation')) {
        return ok({ id: uploading ? 1 : 2, app_slug: state.wrongApp ? 'another' : bot,
          permissions, account: { login: 'karaoke-studio' } });
      }
      assert.deepEqual(JSON.parse(body), { repository_ids: [id], permissions });
      return created({ token: bot, permissions, expires_at: new Date(Date.now() + 3600_000).toISOString() });
    }
    assert.equal(token, bot);
    assert.equal(hostname, pathname.endsWith('/assets') ? 'uploads.github.com' : 'api.github.com');
    if (pathname === storage || pathname === '/repos/karaoke-studio/karaoke-studio') {
      return ok({ id: state.wrongId ? 1 : id, full_name: pathname.slice('/repos/'.length),
        has_issues: true, private: uploading && state.private });
    }
    if (pathname.endsWith('/issues')) {
      state.posts.push(JSON.parse(body));
      if (state.lost) throw new Error('diagnostic');
      return created({ user: { login: 'issues[bot]' }, number: 17 });
    }
    if (pathname === storage + '/releases') {
      if (method === 'GET') {
        const n = Number(searchParams.get('per_page'));
        const start = (Number(searchParams.get('page')) - 1) * n;
        const pages = Math.ceil(state.releases.length / n);
        const headers = pages > 1 ? { Link: '<https://api.github.com' + storage + '/releases?per_page=' + n +
          '&page=' + pages + '>; rel="last"' } : {};
        return Response.json(state.releases.slice(start, start + n), { headers });
      }
      const data = JSON.parse(body);
      assert.equal(data.draft, true);
      assert(!body.includes(manifest.turnstileToken));
      const release = { ...data, id: 31, author: { login: app + '[bot]' },
        assets: [], created_at: new Date().toISOString() };
      state.releases.push(release);
      return created(release);
    }
    const release = state.releases.find(r => r.id === 31);
    if (pathname === storage + '/releases/31/assets') {
      const name = searchParams.get('name');
      const file = Buffer.from(await new Response(body).arrayBuffer());
      if (release.assets.some(a => a.name === name)) return fail(422);
      const asset = { name, id: 20 + release.assets.length, state: 'uploaded', size: file.length,
        digest: 'sha256:' + sha(file), browser_download_url: 'https://untrusted.invalid/?token=secret' };
      release.assets.push(asset);
      return created(asset);
    }
    if (pathname === storage + '/releases/assets/20' && method === 'DELETE') {
      release.assets.shift();
      return deleted();
    }
    if (pathname === storage + '/releases/31') {
      if (!release) return fail(404);
      if (method === 'DELETE') {
        state.releases.splice(state.releases.indexOf(release), 1);
        return deleted();
      }
      if (method === 'PATCH') {
        const data = JSON.parse(body);
        assert.equal(data.make_latest, 'false');
        assert.equal(data.prerelease, true);
        Object.assign(release, data, { published_at: new Date().toISOString() });
      }
      return ok(release);
    }
    if (method === 'DELETE' && pathname.startsWith(storage + '/git/refs/tags/')) return deleted();
    return fail(404);
  };
  const worker = createWorker({}, send);
  const request = (path, method, body, headers) => worker.fetch(new Request(base + path, {
    method, body, duplex: 'half', headers: { 'cf-connecting-ip': '192.0.2.4', ...headers },
  }), env);
  const auth = () => ({ Authorization: 'Bearer ' + state.ticket });
  const post = (path, input, headers) => request(path, 'POST', JSON.stringify(input),
    { 'Content-Type': 'application/json', ...headers });
  return Object.assign(state, { env, request, post,
    async start(input = manifest) {
      const response = await post(batch, input);
      assert.equal(response.status, 201);
      const data = await response.json();
      assert(data.expiresAt > Date.now());
      assert(!state.releases[0].body.includes(data.uploadToken.split('.')[1]));
      state.ticket = data.uploadToken;
    },
    put: (data = zip, index = 0, headers) => request(batch + '/' + index, 'PUT', data, {
      ...auth(), 'Content-Type': sample.type, 'Content-Length': String(data.length), ...headers,
    }),
    submit: patch => post('/v1/feedback', { ...feedback, ...patch }, auth()),
    cancel: () => request(batch, 'DELETE', undefined, auth()),
    sweep: () => worker.scheduled({}, env),
  });
}

test('bounds attachment count, declared size, total, type and digest before any external I/O', async () => {
  const f = setup();
  const at = size => ({ ...sample, size: size * 1024 * 1024 });
  for (const bad of [
    { files: [] }, { files: Array(6).fill(sample) }, { project: 'other' }, { attachmentConsent: false },
    { files: [{ ...sample, name: '../../foo.zip' }] }, { files: [{ ...sample, type: 'text/html' }] },
    { files: [at(51)] }, { files: [at(50), at(31)] }, { files: [{ ...at(11), type: 'image/png' }] },
    { files: [{ ...sample, size: 3.2 }] }, { files: [{ ...sample, sha256: 'short' }] },
    { turnstileToken: '' }, { repo: 'elsewhere' },
  ]) assert((await f.post(batch, { ...manifest, ...bad })).status >= 400);
  assert.equal((await f.post(batch, manifest, { Origin: 'https://example.org' })).status, 403);
  assert.equal((await f.request(batch, 'GET')).status, 405);
  assert.equal((await f.request(batch + '/5', 'PUT')).status, 404);
  assert.equal((await f.put()).status, 403);
  assert.equal(f.calls.length, 0);
  assert.equal(parseUpload({ ...manifest, files: [at(50), at(30)] }).files.length, 2);
});

test('requires Turnstile, submission limit and own private repository even on cached connections', async () => {
  for (const failure of ['challenge', 'limited', 'wrongApp', 'wrongId', 'private', 'credentials']) {
    const f = setup();
    if (failure === 'challenge') f.challenge = { ...good, action: 'other' };
    if (failure === 'limited') f.env.SUBMIT_LIMIT = { limit: async () => ({ success: false }) };
    if (failure === 'wrongApp' || failure === 'wrongId') f[failure] = true;
    if (failure === 'private') f.private = false;
    if (failure === 'credentials') delete f.env.ATTACHMENTS_APP_PRIVATE_KEY;
    assert((await f.post(batch, manifest)).status >= 400);
    assert.equal(f.releases.length, 0);
    assert.equal(f.verified, 1);
  }
  const f = setup();
  await f.start();
  f.private = false;
  assert.equal((await f.put()).status, 502);
  assert.equal((await f.cancel()).status, 502);
  await assert.rejects(f.sweep());
  assert.equal(f.releases.length, 1);
});

test('single verification covers a batch, retries reuse the asset, only canonical links enter the issue', async () => {
  const f = setup();
  await f.start({ ...manifest, files: [sample, describe(mp4, 'video/mp4')] });
  assert.equal((await f.submit()).status, 409);
  assert.equal((await f.put()).status, 200);
  assert.equal((await f.put()).status, 200);
  assert.equal(f.releases[0].assets.length, 1);
  assert.equal((await f.put(mp4, 1, { 'Content-Type': 'video/mp4' })).status, 200);
  assert.equal((await f.submit({ project: 'sug' })).status, 403);
  assert.equal((await f.submit({ publicConsent: false })).status, 400);
  assert.equal((await f.submit({ publicContact: '  ' })).status, 400);
  assert.equal((await f.submit({ publicContact: 'token=hidden' })).status, 400);
  assert.equal((await f.submit({ turnstileToken: 'also' })).status, 400);
  assert.equal(f.posts.length, 0);
  const result = await f.submit({ description: '**Repro**\n\n~~~txt\nunclosed' });
  assert.equal(result.status, 201);
  assert.equal((await result.json()).number, 17);
  assert.equal(f.releases[0].draft, false);
  assert.equal(f.verified, 1);
  const { body } = f.posts[0];
  assert(body.includes('**Repro**\n\n```txt\nunclosed\n```\n\n### 私有附件'));
  for (const name of ['attachment-1.zip', 'attachment-2.mp4']) {
    assert(body.includes('https://github.com/karaoke-studio/feedback-attachments/releases/download/' +
      f.releases[0].tag_name + '/' + name));
  }
  assert(body.includes(feedback.publicContact));
  assert(!JSON.stringify(f.releases[0]).includes(feedback.publicContact));
  assert(!body.includes(f.ticket) && !body.includes(sample.sha256));
  assert.doesNotMatch(body, /untrusted|token=|private-files/);
  assert.equal((await f.submit()).status, 403);
  assert.equal((await f.cancel()).status, 403);
  assert.equal(f.posts.length, 1);
});

test('rejects a forged or expired ticket, invalid bytes, length, MIME, or unexpected file slot', async () => {
  const f = setup();
  await f.start();
  assert.equal((await f.put(zip, 0, { Authorization: 'Bearer 31.' + '0'.repeat(64) })).status, 403);
  assert.equal((await f.put(zip, 1)).status, 400);
  assert.equal((await f.put(zip, 0, { 'Content-Type': 'image/png' })).status, 415);
  assert.equal((await f.put(zip, 0, { 'Content-Length': '0' })).status, 400);
  assert.equal((await f.put(zip, 0, { 'Content-Encoding': 'gzip' })).status, 400);
  assert.equal((await f.put(Buffer.alloc(zip.length))).status, 415);
  const other = Buffer.from(zip);
  other[12]++;
  assert.equal((await f.put(other)).status, 422);
  assert.equal(f.releases[0].assets.length, 0);
  const r = f.releases[0];
  r.body = r.body.replace(/"expiresAt":\d+/, '"expiresAt":1');
  assert.equal((await f.put()).status, 410);
  assert.equal((await f.submit()).status, 410);
  assert.equal(f.posts.length, 0);
});

test('handles fragmented signatures and interrupted streams without posting a report', async () => {
  const f = setup();
  await f.start();
  const stream = chunks => new ReadableStream({ start(controller) {
    for (const bytes of chunks) controller.enqueue(bytes);
    controller.close();
  } });
  const headers = { 'Content-Length': String(zip.length) };
  assert.equal((await f.put(stream([zip.subarray(0, 13)]), 0, headers)).status, 502);
  assert.equal((await f.put(stream([zip.subarray(0, 1), zip.subarray(1, 12), zip.subarray(12)]), 0, headers)).status, 200);
  assert.equal((await f.cancel()).status, 200);
  assert.equal(f.releases.length, 0);
  assert.equal(f.posts.length, 0);
});

test('competing submissions cannot double-post even if the issue response is lost', async () => {
  const f = setup();
  await f.start();
  await f.put();
  f.lost = true;
  const results = await Promise.all([f.submit(), f.submit()]);
  assert.equal(f.posts.length, 1);
  assert(results.every(result => !result.ok));
  assert(results.some(response => response.status === 502));
  assert.equal((await f.submit()).status, 403);
});

test('retry reclaims only a stalled empty starter from the attachment bot', async () => {
  const f = setup();
  await f.start();
  const entry = { id: 20, name: 'attachment-1.zip', state: 'starter', size: 0,
    uploader: { login: app + '[bot]' }, created_at: new Date().toISOString() };
  f.releases[0].assets.push(entry);
  assert.equal((await f.put()).status, 409);
  entry.created_at = new Date(Date.now() - 420_000).toISOString();
  entry.size = 1;
  assert.equal((await f.put()).status, 409);
  entry.size = 0;
  assert.equal((await f.put()).status, 200);
  assert.equal(f.releases[0].assets[0].state, 'uploaded');
});

test('scheduled cleanup only expires marked, bot-owned drafts and published attachments', async () => {
  for (const publish of [true, false]) {
    const f = setup();
    await f.start();
    if (publish) {
      await f.put();
      await f.submit();
    }
    await f.sweep();
    assert.equal(f.releases.length, 1);
    const r = f.releases[0];
    if (publish) r.published_at = new Date(Date.now() - 31 * 86400_000).toISOString();
    else r.body = r.body.replace(/"expiresAt":\d+/, '"expiresAt":1');
    f.releases.push({ ...r, id: 32, body: 'other' }, { ...r, id: 33, author: { login: 'other' } },
      { ...r, id: 34, tag_name: 'v1' });
    await f.sweep();
    assert.equal(f.releases.length, 3);
    assert.equal(f.calls.filter(([, , path]) => path.includes('/git/refs/')).length, Number(publish));
  }
});

test('retention reaches the last page even when hundreds of newer releases are active', async () => {
  const f = setup();
  await f.start();
  const draft = f.releases[0];
  const oldCommit = new Date(Date.now() - 25 * 3600_000).toISOString();
  for (let id = 100; id < 643; id++) f.releases.unshift({ ...draft, id, created_at: oldCommit });
  draft.body = draft.body.replace(/"expiresAt":\d+/, '"expiresAt":1');
  await f.sweep();
  assert.equal(f.releases.length, 543);
  assert(!f.releases.includes(draft));
  assert(f.calls.filter(([, method, path]) => method === 'GET' && path === storage + '/releases').length <= 4);
});

test('a tampered or extra private asset blocks publication, and cancellation races are exclusive', async () => {
  const f = setup();
  await f.start();
  await f.put();
  const draft = f.releases[0];
  const [asset] = draft.assets;
  draft.assets.push({ ...asset, name: 'manual-file' });
  assert.equal((await f.submit()).status, 409);
  draft.assets.pop();
  draft.assets[0] = { ...asset, digest: 'sha256:' + '0'.repeat(64) };
  assert.equal((await f.submit()).status, 409);
  draft.assets[0] = asset;
  const results = await Promise.all([f.cancel(), f.submit()]);
  assert.equal(results.filter(r => r.ok).length, 1);
  assert.equal(f.posts.length, f.releases.length);
});
