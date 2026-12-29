import { test } from 'node:test';
import assert from 'node:assert/strict';
import { generateKeyPairSync, verify } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { createWorker } from '../src/worker.mjs';
import { marker, parseSubmission } from '../src/feedback.mjs';
import { strings } from '../src/strings.mjs';

const template = readFileSync(new URL('../src/form.html', import.meta.url), 'utf8');
const verification = readFileSync(new URL('../src/verify.html', import.meta.url), 'utf8');
const base = 'https://feedback.lin-k.top';
const { publicKey, privateKey } = generateKeyPairSync('rsa', { modulusLength: 2048 });
const pem = privateKey.export({ type: 'pkcs1', format: 'pem' }).toString();
const form = {
  project: 'lin-k', type: 'bug', title: '导出视频时闪退', description: '打开工程并开始导出视频时闪退。',
  publicContact: '小林', publicConsent: true, turnstileToken: 'test-response',
};
const validated = { success: true, hostname: 'feedback.lin-k.top', action: 'feedback' };
const issue = { number: 3, user: { login: 'test-feedback[bot]' }, body: marker, state: 'open', comments: 0 };
const limiter = success => ({ limit: async () => ({ success }) });

function setup({ repo = 'karaoke-studio/karaoke-studio', id = 1209503555, challenge = validated,
                 result = issue, permissions = 'write', status = 201, readStatus = 200,
                 failure = false, isPrivate = false } = {}) {
  const env = {
    GITHUB_APP_CLIENT_ID: 'test-client', GITHUB_APP_PRIVATE_KEY: pem,
    TURNSTILE_SITE_KEY: 'sitekey-for-unit-tests', TURNSTILE_SECRET_KEY: 'test-widget-secret',
    REQUEST_LIMIT: limiter(true), SUBMIT_LIMIT: limiter(true),
  };
  const calls = [];
  const send = async (url, init) => {
    const { pathname, hostname, search } = new URL(url);
    calls.push({ pathname, ...init });
    if (hostname === 'challenges.cloudflare.com') {
      assert.equal(pathname, '/turnstile/v0/siteverify');
      assert.equal(init.body.get('response'), form.turnstileToken);
      assert.equal(init.body.get('secret'), env.TURNSTILE_SECRET_KEY);
      assert.equal(init.body.get('remoteip'), '192.0.2.1');
      return Response.json(challenge);
    }
    assert.equal(hostname, 'api.github.com');
    assert.equal(init.redirect, 'error');
    if (pathname.endsWith('/installation') || pathname.endsWith('/access_tokens')) {
      const [header, claims, signature] = init.headers.Authorization.substring(7).split('.');
      assert(verify('RSA-SHA256', Buffer.from(header + '.' + claims), publicKey, Buffer.from(signature, 'base64url')));
      const { iss, iat, exp } = JSON.parse(Buffer.from(claims, 'base64url'));
      assert.equal(iss, 'test-client');
      assert(exp - iat <= 600 && exp > Date.now() / 1000);
      if (pathname.endsWith('/installation')) {
        assert.equal(pathname, '/repos/' + repo + '/installation');
        return Response.json({ id: 15, app_slug: 'test-feedback', account: { login: 'karaoke-studio' },
          permissions: { issues: permissions } });
      }
      assert.equal(pathname, '/app/installations/15/access_tokens');
      assert.deepEqual(JSON.parse(init.body), { repository_ids: [id], permissions: { issues: 'write' } });
      return Response.json({ token: 'installation-only', expires_at: new Date(Date.now() + 3600_000).toISOString(),
        permissions: { issues: 'write' } }, { status: 201 });
    }
    assert.equal(init.headers.Authorization, 'Bearer installation-only');
    if (pathname === '/repos/' + repo) {
      const hidden = typeof isPrivate === 'function' ? isPrivate() : isPrivate;
      return Response.json({ id, full_name: repo, has_issues: true, private: hidden });
    }
    if (init.method === 'POST') {
      assert.equal(pathname, '/repos/' + repo + '/issues');
      if (failure) throw new Error('sensitive network failure');
      return Response.json(result, { status });
    }
    if (pathname.endsWith('/comments')) {
      assert.equal(search, '?per_page=20&page=1');
      return Response.json([{ user: { login: 'test' }, body: '已确认', author_association: 'MEMBER' }]);
    }
    return Response.json(result, { status: readStatus });
  };
  const worker = createWorker({ page: template, verification }, send);
  const request = (path, options) => worker.fetch(new Request(new URL(path, base), {
    ...options, headers: { 'cf-connecting-ip': '192.0.2.1', ...options?.headers },
  }), env);
  const post = (overrides, headers) => request('/v1/feedback', {
    method: 'POST', body: JSON.stringify({ ...form, ...overrides }),
    headers: { 'Content-Type': 'application/json', ...headers },
  });
  return { env, calls, request, post };
}

test('form has a fresh CSP nonce, no server credentials, and a health check without GitHub I/O', async () => {
  const { request, calls } = setup();
  const a = await request('/');
  const b = await request('/');
  const html = await a.text();
  const csp = a.headers.get('Content-Security-Policy');
  assert(csp.includes("worker-src 'self'"));
  assert(csp.includes("'nonce-" + html.match(/nonce="(.+?)"/)[1] + "'"));
  assert.notEqual(csp, b.headers.get('Content-Security-Policy'));
  assert.match(html, /data-sitekey="sitekey-for-unit-tests"/);
  assert.doesNotMatch(html, /test-widget-secret|PRIVATE KEY|%%|UI_STRINGS/);
  assert.equal((await request('/health')).status, 200);
  assert.equal((await request('https://other.example/v1/feedback/sug/1')).status, 404);
  assert.equal((await request('/v1/feedback/other/1')).status, 404);
  assert.equal((await request('/v1/feedback/sug/1?page=1&x=y', { method: 'PUT' })).status, 405);
  assert.equal((await request('/v1/feedback/sug/1?page=-1')).status, 400);
  assert.equal(calls.length, 0);
});

test('video compression script is read-only and isolated from the network and desktop verification', async () => {
  const worker = createWorker({ page: template, verification, browser: 'window.ready = true;', video: 'self.ready = true;' });
  const request = (path, method) => worker.fetch(new Request('https://feedback.lin-k.top' + path, { method }),
    { TURNSTILE_SITE_KEY: 'test-site-key' });
  const asset = await request('/feedback-video.js');
  assert.equal(asset.status, 200);
  assert.match(asset.headers.get('Content-Type'), /^text\/javascript/);
  assert.equal(asset.headers.get('Content-Security-Policy'), "default-src 'none'");
  assert.equal(asset.headers.get('Cross-Origin-Resource-Policy'), 'same-origin');
  assert.equal(await asset.text(), 'self.ready = true;');
  assert.equal((await request('/feedback-video.js', 'POST')).status, 405);
  const page = await (await request('/')).text();
  assert.match(page, /window\.ready = true/);
  assert.doesNotMatch(page, /self\.ready = true/);
  const verify = await request('/verify');
  assert(!verify.headers.get('Content-Security-Policy').includes('worker-src'));
  assert.doesNotMatch(await verify.text(), /\.ready = true/);
});

test('all page labels and hints have Chinese, English and Japanese translations with matching placeholders', () => {
  for (const [, key] of template.matchAll(/data-(?:text|hint)="(\w+)"/g)) assert(Object.hasOwn(strings, key), key);
  for (const [key, versions] of Object.entries(strings)) {
    assert.equal(versions.length, 3, key);
    for (const copy of versions) {
      assert(copy.trim(), key);
      assert.deepEqual(copy.match(/\{\w+\}/g), versions[0].match(/\{\w+\}/g), key);
    }
  }
});

test('desktop verification accepts only an ephemeral loopback destination and never posts feedback', async () => {
  const { request, calls } = setup();
  const response = await request('/verify');
  const html = await response.text();
  assert.equal(response.status, 200);
  assert.match(response.headers.get('content-security-policy'), /frame-ancestors 'none'/);
  assert.doesNotMatch(html, /<form|test-widget-secret|PRIVATE KEY|%%/);
  assert.equal((await request('/verify', {method: 'POST'})).status, 405);
  const source = html.match(/<script nonce="[^"]+">([\s\S]*?)<\/script>/)[1];
  const state = 'a'.repeat(48);
  for (const port of ['0', '80', '1234@example.com', '65536', '43210']) {
    const scripts = [], targets = [];
    const context = {
      innerWidth: 810, URLSearchParams,
      location: { hash: '#port=' + port + '&state=' + state + '&lang=ja&url=https://example.org',
        replace: url => targets.push(url) },
      document: { documentElement: {}, querySelector: () => ({}), createElement: () => ({}),
        head: { append: script => scripts.push(script.src) } },
      turnstile: { render(selector, options) {
        assert.equal(options.action, 'feedback');
        assert.equal(options.language, 'ja');
        options.callback('local+test/response');
      } },
    };
    runInNewContext(source, context);
    if (port === '43210') {
      assert.equal(scripts.length, 1);
      context.ready();
      assert.deepEqual(targets, ['http://127.0.0.1:43210/feedback/' + state + '#local%2Btest%2Fresponse']);
    } else {
      assert.equal(scripts.length, 0);
    }
  }
  assert.equal(calls.length, 0);
});

test('only accepts explicit public, bounded JSON for the two projects', async () => {
  const { post, request, calls } = setup();
  for (const bad of [
    { project: '__proto__' }, { project: '../wrong' }, { repo: 'org/repo' }, { type: 'pr' },
    { publicConsent: 'true' }, { publicConsent: false }, { title: '\n' }, { title: 'x\nyyy' },
    { description: {} }, { logs: '-----BEGIN RSA PRIVATE KEY-----' }, { description: 'A'.repeat(6001) },
    { attachmentUrl: 'http://demo.test' }, { attachmentUrl: 'https://user:pass@example.org' },
    { attachmentUrl: 'javascript:evil()' }, { attachmentUrl: 'https://bad link' }, { file: 'raw' },
  ]) assert.equal((await post(bad)).status, 400);
  assert.equal((await post({}, { origin: 'https://example.org' })).status, 403);
  assert.equal((await post({}, { 'Content-Type': 'text/plain' })).status, 415);
  assert.equal((await post({ description: 'a'.repeat(65536) })).status, 413);
  assert.equal((await request('/v1/feedback', { method:'POST', headers: { 'Content-Type':'application/json' }, body:'{' })).status, 400);
  assert.equal(calls.length, 0);
});

test('requires a valid public contact and explicit consent before contacting any upstream', async () => {
  const { post, calls } = setup();
  for (const publicContact of [undefined, '', '　 ', '\u200b']) {
    const response = await post({ publicContact });
    assert.equal(response.status, 400);
    assert.deepEqual(await response.json(), { error: 'contact_required' });
  }
  for (const publicContact of [true, {}, null, '😀'.repeat(128), 'a\nb', 'a\u2028b', 'a\u202eb',
    'a\ud800', 'token=private', '-----BEGIN RSA PRIVATE KEY-----']) {
    const response = await post({ publicContact });
    assert.equal(response.status, 400);
    assert.deepEqual(await response.json(), { error: 'invalid_contact' });
  }
  assert.equal((await post({ publicNickname: 'ambiguous' })).status, 400);
  assert.equal((await post({ publicContact: 'person@example.test', publicConsent: false })).status, 400);
  assert.equal(calls.length, 0);
});

test('public contacts preserve addresses only in the self-reported contact line', async () => {
  for (const project of ['lin-k', 'sug']) {
    for (const contact of ['小明🎵', '1234567', '+86 180-0000-0000', 'user+qq@example.test']) {
      const { issue } = parseSubmission({ ...form, project, publicContact: '  ' + contact + '  ' });
      assert(issue.body.startsWith(marker));
      assert(issue.body.includes('**联系方式（自填）** ` ' + contact + ' `\n\n' + form.description));
      assert(!issue.title.includes(contact));
    }
  }
  const { issue } = parseSubmission({ ...form, publicContact: '小白 `K` @bot' });
  assert(issue.body.includes('**联系方式（自填）** `` 小白 `K` @bot ``\n\n'));
  const { post, calls } = setup();
  const email = 'user+qq@example.test';
  const response = await post({ publicContact: email, description: 'Description ' + email, logs: email });
  assert.equal(response.status, 201);
  const body = JSON.parse(calls.at(-1).body).body;
  assert.equal(body.split(email).length, 2);
  assert(body.includes('Description \\[邮箱\\]'));
  assert(body.includes('### 诊断日志\n\n    [邮箱]'));
  assert(!(await response.text()).includes(email));
  assert.equal((await post({ publicContact: undefined, publicNickname: '旧表单' })).status, 201);
  assert(JSON.parse(calls.at(-1).body).body.includes('旧表单'));
});

test('redacts common secrets and user paths, while keeping images and mentions inert', () => {
  const { issue } = parseSubmission({ ...form, title: '请 @someone 帮忙',
    description: 'x@y.example\n\n![x](https://host.test) @everyone',
    logs: 'C:\\Users\\Jane\\Desktop\\file.mp4\nAuthorization: Bearer private123\napi_key=hidden',
    attachmentUrl: 'https://files.example.org/example.zip' });
  assert.doesNotMatch(issue.title, /@/);
  assert.doesNotMatch(issue.body, /x@y|Jane|private123|hidden/);
  assert.match(issue.body, /x ＠everyone/);
  assert.doesNotMatch(issue.body, /host\.test|@everyone|!\[x\]/);
  assert.match(issue.body, /    https:\/\/files.example.org\/example.zip/);
});

test('formats the public description, closes an unfinished fence and keeps diagnostics literal', () => {
  const description = [
    '### Steps', '1. **Start**', '2. _Open_ `demo.mp4`', '', '> ~~old~~', '',
    '- [x] Done', '- [ ] Waiting', '', '| File | Size |', '| --- | --- |', '| demo | 1 |',
    '', '[Manual](https://docs.example.org/guide)', '', '```js', 'const test = 1;',
  ].join('\n');
  const { issue } = parseSubmission({ ...form, description, version: '4.5.0', logs: '### debug\n**literal**' });
  for (const part of ['### Steps', '1. **Start**', '2. *Open* `demo.mp4`', '> ~~old~~',
    '- [x] Done\n- [ ] Waiting', '| demo | 1 |', '[Manual](<https://docs.example.org/guide>) (docs.example.org)',
    '```js\nconst test = 1;\n```\n\n### 环境', '### 诊断日志\n\n    ### debug\n    **literal**']) {
    assert(issue.body.includes(part), part);
  }
});

test('public Markdown cannot publish embedded resources, hidden destinations or clickable unsafe links', () => {
  const description = [
    '![photo][ref] [good](https://github.com/karaoke-studio) [bad][badref]',
    '[bad](javascript:alert) [local](file:///tmp) [loopback](https://127.0.0.1/)',
    '[bad](http://example.org) [x](https://user:pass@example.org/file) [other](https://hidden.local)',
    '![nested](https://private.example/pixel) @alice <img src="example">',
    '', '[ref]: https://images.example/test', '[badref]: data:text/abc', '',
    '~~~mermaid', 'test', '~~~',
  ].join('\n');
  const { issue } = parseSubmission({ ...form, description });
  assert.match(issue.body, /github\.com\/karaoke-studio/);
  assert.match(issue.body, /＠alice &lt;img src="example"&gt;/);
  assert.doesNotMatch(issue.body, /@alice|!\[|<img|```mermaid|private\.example|images\.example|data:text|javascript:|file:\/\/|127\.0\.0\.1|http:\/\/example|hidden\.local|user:pass/);
});

test('fails closed on absent, invalid, expired, foreign or wrong-action challenge', async () => {
  const blank = setup();
  assert.equal((await blank.post({ turnstileToken: '' })).status, 403);
  assert.equal(blank.calls.length, 0);
  for (const challenge of [{}, {success: false}, { ...validated, hostname:'other.example' }, { ...validated, action:'login' }]) {
    const { post, calls } = setup({ challenge });
    assert.equal((await post()).status, 403);
    assert.equal(calls.length, 1);
  }
  const missing = setup();
  delete missing.env.TURNSTILE_SECRET_KEY;
  assert.equal((await missing.post()).status, 503);
  assert.equal(missing.calls.length, 0);
});

test('applies edge limits before verification and before GitHub', async () => {
  for (const field of ['REQUEST_LIMIT', 'SUBMIT_LIMIT']) {
    const { env, calls, post } = setup();
    env[field] = limiter(false);
    const response = await post();
    assert.equal(response.status, 429);
    assert.equal(response.headers.get('Retry-After'), '60');
    assert.equal(calls.length, field === 'REQUEST_LIMIT' ? 0 : 1);
  }
});

test('authenticates using either key encoding and scopes each token to its target repository', async () => {
  for (const [project, repo, id, type] of [
    ['lin-k', 'karaoke-studio/karaoke-studio', 1209503555, 'bug'],
    ['sug', 'karaoke-studio/StrangeUtaGame', 1211491378, 'feature'],
  ]) {
    const { env, post, calls } = setup({ repo, id });
    if (project === 'sug') env.GITHUB_APP_PRIVATE_KEY = privateKey.export({ format: 'pem', type: 'pkcs8' }).toString().replaceAll('\n', '\\n');
    const response = await post({ project, type });
    assert.equal(response.status, 201);
    assert.deepEqual(await response.json(), { number: 3, url: 'https://github.com/' + repo + '/issues/3' });
    const payload = JSON.parse(calls.at(-1).body);
    assert.deepEqual(Object.keys(payload), ['title', 'body']);
    assert(payload.body.startsWith(marker));
    assert(payload.title.includes(project === 'sug' ? 'SUG · 功能建议' : 'Lin-K · 问题反馈'));
    assert(!payload.body.includes(form.turnstileToken));
    await post({ project, type });
    assert.equal(calls.filter(c => c.pathname.endsWith('/access_tokens')).length, 1);
    assert.equal(calls.filter(c => c.pathname.endsWith('/siteverify')).length, 2);
  }
});

test('invalid credentials or an inaccessible repository never create issues', async () => {
  for (const options of [{ permissions: 'read' }, { isPrivate: true }, { invalidKey: true }]) {
    const { post, env, calls } = setup(options);
    if (options.invalidKey) env.GITHUB_APP_PRIVATE_KEY = 'missing';
    assert((await post()).status >= 500);
    assert(!calls.some(c => c.pathname.endsWith('/issues')));
  }
});

test('a cached token cannot expose new data after a visibility change', async () => {
  let hidden = false;
  const { request, post, calls } = setup({ isPrivate: () => hidden });
  assert.equal((await request('/v1/feedback/lin-k/3')).status, 200);
  hidden = true;
  assert.equal((await request('/v1/feedback/lin-k/3')).status, 502);
  assert.equal((await post()).status, 502);
  assert.equal(calls.filter(c => c.pathname.includes('/issues')).length, 1);
});

test('a GitHub rate limit does not leak the response or prompt an immediate retry', async () => {
  const { post } = setup({ status: 429, result: { message: 'private diagnostic' } });
  const response = await post();
  assert.equal(response.status, 429);
  assert.deepEqual(await response.json(), { error: 'github_busy' });
});

test('does not expose upstream diagnostics or retry a potentially successful write', async () => {
  for (const options of [{ failure: true }, { status: 503 }, { result: { message: 'sensitive' } }]) {
    const { post, calls } = setup(options);
    const result = await post();
    assert.equal(result.status, 502);
    assert.deepEqual(await result.json(), { error: 'submission_uncertain' });
    assert.equal(calls.filter(c => c.pathname.endsWith('/issues')).length, 1);
  }
});

test('limits status and replies to this bot’s marked issues', async () => {
  const path = '/v1/feedback/lin-k/3';
  for (const readStatus of [404, 410]) {
    const response = await setup({ readStatus }).request(path);
    assert.equal(response.status, 404);
    assert.deepEqual(await response.json(), { error: 'not_found' });
  }
  for (const result of [{ ...issue, user:{ login: 'other' } }, { ...issue, body:'not feedback' }, { ...issue, pull_request:{} }]) {
    const { request, calls } = setup({ result });
    assert.equal((await request(path)).status, 404);
    assert(!calls.some(c => c.pathname.endsWith('/comments')));
  }
  const { request } = setup({ result: { ...issue, comments: 25 } });
  const data = await (await request(path)).json();
  assert.equal(data.nextPage, 2);
  assert.equal(data.comments[0].maintainer, true);
  assert.equal(data.comments[0].body, '已确认');
  assert.equal(data.state, 'open');
});
