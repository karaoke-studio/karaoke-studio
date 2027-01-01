import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { after, before, test } from 'node:test';
import { spawnSync } from 'node:child_process';
import { BufferSource, Input, MP4 } from 'mediabunny';
import { chromium } from 'playwright-core';
import { parseUpload } from '../src/attachment-files.mjs';
import { parseSubmission } from '../src/feedback.mjs';
import { strings } from '../src/strings.mjs';
import { createWorker } from '../src/worker.mjs';

const root = 'https://feedback.lin-k.top';
const endpoint = '/v1/feedback/attachments';
const token = '123.' + 'a'.repeat(64);
const read = name => readFileSync(new URL('../' + name, import.meta.url), 'utf8');
const worker = createWorker({
  page: read('src/form.html'), browser: read('dist/browser.bundle.txt'), video: read('dist/video.bundle.txt'),
});
const zip = { name: 'confidential.zip', mimeType: 'application/zip', buffer: Buffer.from('PK\x03\x04local sample zip') };
let browser;
before(async () => { browser = await chromium.launch({ channel: process.env.FEEDBACK_BROWSER || 'chrome' }); });
after(async () => { await browser?.close(); });

// Fulfil every request in-process, including the challenge. Never hit production.
async function open(t, intercept, options = {}) {
  const page = await browser.newPage({ locale: 'zh-CN', ...options });
  const errors = [], calls = [];
  page.setDefaultTimeout(7000);
  t.after(async () => {
    await page.close();
    assert.deepEqual(errors, []);
  });
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url());
    const method = req.method(), path = url.pathname;
    if (url.hostname === 'challenges.cloudflare.com') {
      return route.fulfill({ contentType: 'text/javascript', body: `
        const input = document.createElement('input');
        input.type = 'hidden';
        input.name = 'cf-turnstile-response';
        document.getElementById('challenge').append(input);
        window.turnstile = { reset() { input.value = 'response'; verified(input.value); } };
        window.turnstile.reset();` });
    }
    if (url.origin !== root) {
      errors.push(url.origin);
      return route.abort();
    }
    if (path === '/' || path === '/feedback-video.js') {
      const res = await worker.fetch(new Request(req.url()), { TURNSTILE_SITE_KEY: 'test-site-key' });
      return route.fulfill({ headers: Object.fromEntries(res.headers), body: await res.text() });
    }
    const body = method === 'POST' ? req.postDataJSON() : req.postDataBuffer();
    const auth = req.headers().authorization;
    const call = { path, method, body, auth, type: req.headers()['content-type'] };
    calls.push(call);
    if (intercept && await intercept(route, call)) return;
    if (method === 'GET') {
      const nextPage = url.search === '?page=1' ? 2 : null;
      return route.fulfill({ json: {
        number: 17, title: 'Local <test>', state: 'open', url: 'https://github.com/example/example/issues/17',
        comments: [{ author: 'helper', body: '<em>reply</em>', maintainer: true, createdAt: '2026-01-01' }],
        nextPage,
      } });
    }
    if (method === 'DELETE') return route.fulfill({ json: { cancelled: true } });
    if (method === 'PUT') return route.fulfill({ json: { uploaded: true, index: Number(path.at(-1)) } });
    const json = path === endpoint ? { uploadToken: token, expiresAt: Date.now() + 1_800_000 } : { number: 17 };
    return route.fulfill({ status: 201, json });
  });
  await page.goto(root + '/#project=sug&type=feature&title=Sample&description=Measure+the+example');
  await page.waitForFunction(() => window.turnstile);
  await page.fill('[name=publicContact]', '小林');
  await page.check('[name=publicConsent]');
  return { page, calls };
}

test('writing and file suggestions follow the draft type and language without becoming form data', async t => {
  const { page, calls } = await open(t, null, { viewport: { width: 320, height: 710 } });
  assert.match(strings.bugHint[0], /诊断包/);
  assert.doesNotMatch(strings.bugHint[0], /贴出原文/);
  assert.match(strings.bugFiles[0], /全局设置 → 关于.*生成诊断包.*ZIP/);
  assert.match(strings.featureHint[0], /比如.*打轴[\s\S]*标记/);
  const guide = page.locator('#writingGuide');
  const editor = page.locator('#description');
  const title = page.locator('#send [name=title]');
  const kind = page.locator('#send [name=type]');
  // The shared draft opens as a feature request, even though the form defaults to bug reports.
  assert.equal(await guide.textContent(), strings.featureGuide[0]);
  assert(await guide.isVisible());
  await title.fill('');
  await editor.fill('');
  assert(await guide.isHidden());
  for (const type of ['feature', 'bug']) {
    await kind.selectOption(type);
    for (const [i, lang] of ['zh', 'en', 'ja'].entries()) {
      await page.selectOption('#language', lang);
      assert.equal(await title.getAttribute('placeholder'), strings[type + 'Title'][i]);
      assert.equal(await editor.getAttribute('placeholder'), strings[type + 'Hint'][i]);
      assert.equal(await guide.textContent(), strings[type + 'Guide'][i]);
      assert.equal(await page.textContent('#fileSuggestion'), strings[type + 'Files'][i]);
      assert(await editor.evaluate(el => el.scrollHeight <= el.clientHeight));
      assert.equal(await title.inputValue(), '');
      assert.equal(await editor.inputValue(), '');
    }
  }
  await page.selectOption('#language', 'zh');
  const top = await editor.evaluate(el => el.offsetTop);
  await editor.fill('**User draft**');
  assert(await guide.isVisible());
  assert.equal(await editor.evaluate(el => el.offsetTop), top);
  await page.setInputFiles('#picker', zip);
  await page.check('#attachmentConsent');
  await page.click('#togglePreview');
  await kind.selectOption('feature');
  assert.equal(await page.textContent('#preview'), 'User draft');
  assert.equal(await editor.inputValue(), '**User draft**');
  assert(await page.isChecked('#attachmentConsent'));
  assert.equal(await page.locator('.file').count(), 1);
  assert.equal(calls.length, 0);
});

// Dispatch the browser's paste payload without reading or replacing the OS clipboard.
async function paste(page, count = 1) {
  return page.evaluate(async n => {
    const data = new DataTransfer();
    data.setData('text/plain', 'clipboard text');
    const canvas = document.createElement('canvas');
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = '#357951';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    const blob = await new Promise(resolve => canvas.toBlob(resolve));
    for (let i = 0; i < n; i++) data.items.add(new File([blob], 'image.png', { type: 'image/png' }));
    const event = new ClipboardEvent('paste', { clipboardData: data, bubbles: true, cancelable: true });
    document.activeElement.dispatchEvent(event);
    return event.defaultPrevented;
  }, count);
}

test('only the focused attachment zone pastes images and the thumbnail stays private', async t => {
  const { page, calls } = await open(t, null, { viewport: { width: 320, height: 710 }, colorScheme: 'dark' });
  await page.focus('#description');
  assert(!await paste(page));
  await page.click('#pasteHint');
  assert(await page.locator('#drop').evaluate(el => el === document.activeElement));
  assert(!await paste(page, 0));
  assert.equal(await page.locator('.file').count(), 0);
  assert(await paste(page));
  await page.waitForFunction(() => {
    const canvas = document.querySelector('.file canvas');
    return canvas?.getContext('2d').getImageData(32, 20, 1, 1).data[1] === 121;
  });
  assert.equal(await page.textContent('.file bdi'), '截图_001.png');
  await page.check('#attachmentConsent');
  await page.focus('#browse');
  assert(await paste(page));
  await page.waitForSelector('.file:nth-child(2) canvas');
  assert(!await page.isChecked('#attachmentConsent'));
  assert(await paste(page, 4));
  await page.waitForSelector('#fileError[data-text="attachment_count"]');
  assert.equal(await page.locator('.file').count(), 2);
  assert(await paste(page, 2));
  await page.waitForSelector('.file:nth-child(4) canvas');
  assert.deepEqual(await page.locator('.file bdi').allTextContents(),
    ['截图_001.png', '截图_002.png', '截图_003.png', '截图_004.png']);
  for (const [index, lang] of ['zh', 'en', 'ja'].entries()) {
    await page.selectOption('#language', lang);
    const shortcut = await page.evaluate(() => navigator.platform.startsWith('Mac') ? '⌘V' : 'Ctrl+V');
    assert.equal(await page.textContent('#pasteHint'), strings.pasteHint[index].replace('{n}', shortcut));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  for (let i = 0; i < 3; i++) await page.locator('.file button').first().click();
  assert.equal(await page.locator('.file canvas').count(), 1);
  assert.equal(await page.textContent('.file bdi'), '截图_004.png');
  assert.equal(await page.inputValue('#description'), 'Measure the example');
  assert.equal(calls.length, 0);
  await page.check('#attachmentConsent');
  await page.click('#publish');
  await page.waitForSelector('#result');
  assert.equal(calls[1].type, 'image/png');
  assert.equal(calls[1].body.readUInt32BE(16), 300); // Original width, not the preview.
  assert(!JSON.stringify(calls[2].body).includes('截图'));
  assert.equal(await page.locator('.file').count(), 0);
});

test('browsed images also get previews and removing one keeps other files intact', async t => {
  const { page, calls } = await open(t);
  const data = await page.evaluate(() => document.createElement('canvas').toDataURL().split(',')[1]);
  await page.setInputFiles('#picker', [zip, { name: 'photo.png', mimeType: 'image/png', buffer: Buffer.from(data, 'base64') }]);
  await page.waitForSelector('.file:nth-child(2) canvas[width="128"]');
  assert.equal(await page.locator('.file canvas').count(), 1);
  await page.click('.file:nth-child(2) button');
  assert.equal(await page.locator('.file canvas').count(), 0);
  assert.equal(await page.textContent('.file bdi'), zip.name);
  assert.equal(calls.length, 0);
});

test('the attachment hint uses Command on macOS', async t => {
  const { page } = await open(t);
  await page.addInitScript(() => Object.defineProperty(navigator, 'userAgentData', { value: { platform: 'macOS' } }));
  await page.reload();
  await page.waitForFunction(() => document.getElementById('pasteHint').textContent);
  assert.match(await page.textContent('#pasteHint'), /⌘V/);
});

test('public contact is required, renews consent and stays out of drafts, uploads and storage', async t => {
  const { page, calls } = await open(t);
  const contact = page.locator('[name=publicContact]');
  const consent = page.locator('[name=publicConsent]');
  await page.goto(root + '/#project=sug&type=feature&title=Sample&description=Measure+the+example&publicContact=ignore&publicNickname=ignore');
  await page.reload();
  await page.waitForFunction(() => window.turnstile);
  assert.equal(await contact.inputValue(), '');
  assert(await contact.evaluate(el => el.required));
  await page.fill('#send [name=title]', 'Sample');
  await page.fill('#description', 'Measure the example');
  await page.setInputFiles('#picker', zip);
  await page.check('#attachmentConsent');
  for (const value of ['', '　 ', '\u200b', 'token=private']) {
    await contact.fill(value);
    await consent.check();
    await page.click('#publish');
    assert(!await contact.evaluate(el => el.checkValidity()));
    assert.equal(calls.length, 0);
  }
  await contact.fill('12345678');
  assert(await contact.evaluate(el => el.checkValidity()));
  assert(!await consent.isChecked());
  await consent.check();
  const email = 'user+test@example.test';
  await contact.fill('  ' + email + '  ');
  assert(!await consent.isChecked());
  await consent.check();
  for (const [index, lang] of ['zh', 'en', 'ja'].entries()) {
    await page.selectOption('#language', lang);
    assert.equal(await page.textContent('#consentText'), strings.consent[index]);
    assert.equal(await contact.getAttribute('placeholder'), strings.contactHint[index]);
    assert.equal(await contact.inputValue(), '  ' + email + '  ');
    assert(await consent.isChecked());
  }
  await page.click('#publish');
  await page.waitForSelector('#result');
  assert(!JSON.stringify(calls.find(c => c.path === endpoint).body).includes(email));
  const report = calls.find(c => c.path === '/v1/feedback').body;
  assert.equal(report.publicContact, email);
  assert(report.publicConsent);
  assert(!await page.evaluate(value => JSON.stringify(localStorage).includes(value), email));
  await page.click('#newTab');
  assert.equal(await contact.inputValue(), '');
  assert(!await consent.isChecked());
});

test('browser uploads privately with distinct consent, keeps successful PUTs and retries the interrupted one', async t => {
  let fail = true;
  const { page, calls } = await open(t, async (route, call) => {
    if (call.path === endpoint + '/1' && fail) {
      fail = false;
      await route.fulfill({ status: 502, json: { error: 'attachment_interrupted' } });
      return true;
    }
  });
  await page.evaluate(() => {
    const transfer = new DataTransfer();
    transfer.items.add(new File(['GIF89a0123456789'], '<a>.gif'));
    document.dispatchEvent(new DragEvent('drop', { dataTransfer: transfer }));
  });
  await page.waitForSelector('#files li');
  assert.equal(await page.textContent('.file bdi'), '<a>.gif');
  await page.setInputFiles('#picker', zip);
  await page.waitForSelector('#files li:nth-child(2)');
  await page.click('#publish');
  assert.equal(calls.length, 0);
  await page.check('#attachmentConsent');
  await page.click('#publish');
  await page.waitForSelector('#publish[data-text="retryUpload"]');
  assert.equal(await page.locator('.done').count(), 1);
  await page.selectOption('#language', 'ja');
  assert.equal(await page.textContent('#publish'), 'アップロードを再試行');
  await page.click('#publish');
  await page.waitForSelector('#result');
  assert.deepEqual(calls.map(c => c.path), [endpoint, endpoint + '/0', endpoint + '/1', endpoint + '/1',
    '/v1/feedback', '/v1/feedback/sug/17']);
  const manifest = parseUpload(calls[0].body);
  assert.equal(manifest.project, 'sug');
  assert.equal(manifest.turnstileToken, 'response');
  for (const [i, put] of [calls[1], calls[3]].entries()) {
    assert.equal(put.auth, 'Bearer ' + token);
    assert.deepEqual(manifest.files[i], {
      type: put.type, size: put.body.length, sha256: createHash('sha256').update(put.body).digest('hex'),
    });
  }
  const post = calls[4];
  assert.equal(post.auth, 'Bearer ' + token);
  assert(!Object.hasOwn(post.body, 'turnstileToken'));
  assert.equal(parseSubmission(post.body, { withAttachments: true }).project.name, 'SUG');
  assert(!JSON.stringify(post.body).includes('confidential'));
  assert.equal(await page.evaluate(() => JSON.stringify(localStorage)), '{"lin-k.feedback.recent":"sug/17"}');
  assert.equal(await page.textContent('#comments p'), '<em>reply</em>');
  await page.click('#more');
  await page.waitForSelector('#comments article:nth-child(2)');
  await page.reload();
  await page.selectOption('#recent', 'sug/17');
  await page.waitForSelector('#result');
  await page.click('#clear');
  assert.equal(await page.evaluate(() => localStorage.length), 0);
});

test('rejects invalid selections as a unit, resets private consent and preserves a mobile draft across languages', async t => {
  const { page, calls } = await open(t, null, { viewport: { width: 320, height: 710 }, colorScheme: 'dark' });
  await page.setInputFiles('#picker', zip);
  await page.check('#attachmentConsent');
  await page.setInputFiles('#picker', [ { ...zip, name: 'valid.zip' }, { ...zip, name: 'fake.mp4' } ]);
  await page.waitForSelector('#fileError[data-text="attachment_type"]');
  assert.equal(await page.locator('.file').count(), 1);
  await page.selectOption('#send [name=project]', 'lin-k');
  assert.equal(await page.isChecked('#attachmentConsent'), false);
  await page.click('summary');
  await page.click('#fill');
  assert(await page.inputValue('[name=platform]'));
  assert.equal(await page.inputValue('[name=version]'), '');
  for (const lang of ['ja', 'en', 'zh']) {
    await page.selectOption('#language', lang);
    assert.equal(await page.inputValue('[name=description]'), 'Measure the example');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  }
  await page.click('.file button');
  assert.equal(await page.isVisible('#private'), false);
  await page.click('#publish');
  await page.waitForSelector('#result');
  assert.equal(calls.length, 2);
  assert.equal(calls[0].auth, undefined);
  assert.equal(calls[0].body.publicContact, '小林');
  assert.equal(parseSubmission(calls[0].body).turnstileToken, 'response');
  assert.equal(calls[1].path, '/v1/feedback/lin-k/17');
});

for (const pause of ['POST', 'PUT']) {
  test('cancel during ' + pause + ' removes the private draft without posting an issue', async t => {
    let resume;
    const gate = new Promise(resolve => { resume = resolve; });
    const { page, calls } = await open(t, async (_route, call) => {
      if (call.method === pause) await gate;
    });
    await page.setInputFiles('#picker', zip);
    await page.check('#attachmentConsent');
    const started = page.waitForRequest(req => req.method() === pause);
    await page.click('#publish');
    await started;
    const deleted = page.waitForRequest(req => req.method() === 'DELETE');
    await page.click('#cancel');
    resume();
    assert.equal((await deleted).headers().authorization, 'Bearer ' + token);
    assert.equal(await page.inputValue('[name=title]'), 'Sample');
    assert.equal(await page.locator('.file').count(), 1);
    assert.equal(await page.isEnabled('#publish'), true);
    assert(!calls.some(c => c.path === '/v1/feedback'));
  });
}

test('a definite rejection can reuse the ticket, an ambiguous final POST is never repeated', async t => {
  let count = 0;
  const { page, calls } = await open(t, async (route, call) => {
    if (call.path === '/v1/feedback') {
      if (++count === 1) await route.fulfill({ status: 429, json: { error: 'rate_limited' } });
      else await route.abort();
      return true;
    }
  });
  await page.setInputFiles('#picker', zip);
  await page.check('#attachmentConsent');
  await page.click('#publish');
  await page.waitForSelector('#publish[data-text="retrySubmit"]');
  await page.click('#publish');
  await page.waitForSelector('#notice[data-text="submission_uncertain"]');
  assert.equal(await page.isChecked('[name=publicConsent]'), false);
  assert.deepEqual(calls.map(c => c.path), [endpoint, endpoint + '/0', '/v1/feedback', '/v1/feedback']);
});

test('cancel while waiting for a fresh challenge ignores a late verification', async t => {
  const { page, calls } = await open(t);
  await page.evaluate(() => { document.querySelector('[name=cf-turnstile-response]').value = ''; });
  await page.click('#publish');
  await page.waitForSelector('#phase[data-text=verifying]');
  await page.click('#cancel');
  await page.evaluate(() => window.verified('later'));
  assert.equal(calls.length, 0);
  assert.equal(await page.inputValue('[name=title]'), 'Sample');
});

test('oversized MP4 is compressed in-browser, retaining video and audio. A smaller MP4 is sent byte-for-byte', async t => {
  const source = spawnSync('ffmpeg', [
    '-v', 'error', '-nostdin', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=30',
    '-f', 'lavfi', '-i', 'anullsrc=r=48000:cl=stereo', '-t', '2', '-c:v', 'libx264', '-c:a', 'aac',
    '-movflags', 'frag_keyframe+empty_moov', '-f', 'mp4', 'pipe:1',
  ], { windowsHide: true });
  if (source.error?.code === 'ENOENT') return t.skip('FFmpeg is needed to generate the MP4 sample');
  assert.equal(source.status, 0, source.stderr?.toString());
  const { page, calls } = await open(t);
  await page.evaluate(base64 => {
    const source = Uint8Array.from(atob(base64), c => c.charCodeAt(0));
    // A legal MP4 free-space box exercises the size threshold with a short clip.
    const padding = new Uint8Array(50 * 1024 * 1024);
    new DataView(padding.buffer).setUint32(0, padding.length);
    padding.set([102, 114, 101, 101], 4);
    const items = new DataTransfer();
    items.items.add(new File([source, padding], 'large.mp4'));
    items.items.add(new File([source], 'small.mp4'));
    document.dispatchEvent(new DragEvent('drop', { dataTransfer: items }));
  }, source.stdout.toString('base64'));
  await page.check('#attachmentConsent');
  await page.click('#publish');
  await page.waitForSelector('#notice:not(:empty)', { timeout: 30000 });
  assert.equal(await page.getAttribute('#notice', 'data-text'), 'sent', await page.textContent('#notice'));
  const [large, small] = calls.filter(c => c.method === 'PUT');
  assert(large.body.length <= 50 * 1024 * 1024);
  assert.deepEqual(small.body, source.stdout);
  const input = new Input({ source: new BufferSource(large.body), formats: [MP4] });
  try {
    assert.equal(await (await input.getPrimaryVideoTrack()).getCodec(), 'avc');
    assert.equal(await (await input.getPrimaryAudioTrack()).getCodec(), 'aac');
    assert(await input.computeDuration() >= 1.95);
  } finally { input.dispose(); }
});

test('formatting and preview are local, reversible and preserve selected files and raw Markdown across languages', async t => {
  const { page, calls } = await open(t);
  await page.setInputFiles('#picker', zip);
  await page.check('#attachmentConsent');
  const editor = page.locator('#description');
  await editor.fill('😀 Lin-K demo');
  await editor.evaluate(el => el.setSelectionRange(3, 8));
  await page.click('[data-format=bold]');
  assert.equal(await editor.inputValue(), '😀 **Lin-K** demo');
  await page.click('[data-format=bold]');
  assert.equal(await editor.inputValue(), '😀 Lin-K demo');
  await editor.fill('Step 1\nStep 2');
  await editor.selectText();
  await page.click('[data-format=ordered]');
  assert.equal(await editor.inputValue(), '1. Step 1\n2. Step 2');
  const raw = '### Steps\n\n**Lin-K** _test_ `demo.mp4`\n\n- [x] one\n- [ ] two\n\n' +
    '![screenshot](https://example.org/img) [bad](javascript:alert) [safe](https://github.com/karaoke-studio) ' +
    '<img src=x onerror="alert(1)"> @name\n\n~~~js\nconst n = 1;\n~~~';
  await editor.fill(raw);
  await page.click('#togglePreview');
  await page.selectOption('#language', 'ja');
  assert.equal(await page.textContent('#togglePreview'), '編集');
  assert.equal(await page.textContent('#preview strong'), 'Lin-K');
  assert.equal(await page.textContent('#preview h3'), 'Steps');
  assert.equal(await page.locator('#preview input:disabled').count(), 2);
  assert.equal(await page.locator('#preview img, #preview script').count(), 0);
  assert.equal(await page.locator('#preview a').count(), 1);
  assert.equal(await page.textContent('#preview pre code'), 'const n = 1;');
  assert.match(await page.textContent('#preview'), /＠name/);
  await page.click('#togglePreview');
  assert.equal(await editor.inputValue(), raw);
  assert.equal(await page.isChecked('#attachmentConsent'), true);
  assert.equal(calls.length, 0);
  await page.click('#togglePreview');
  await page.click('#publish');
  await page.waitForSelector('#result');
  assert.equal(calls.find(c => c.path === '/v1/feedback').body.description, raw);
  await page.click('#newTab');
  assert.equal(await editor.isVisible(), true);
  assert.equal(await editor.inputValue(), '');
  assert(await page.isHidden('#writingGuide'));
  assert.equal(await page.textContent('#fileSuggestion'), strings.bugFiles[2]);
});

test('Markdown replies render isolated lists, links and tables, with no active HTML or images', async t => {
  const { page } = await open(t, async (route, call) => {
    if (call.method !== 'GET') return;
    const replies = ['```\n**literal**', '**fix**\n\n> Status\n\n| a | b |\n|---|---|\n| 1 | 2 |',
      '![bad](https://example.org/test.png) <script>alert(1)</script> [not safe](file:///a) [help](https://docs.example.org/a)'];
    await route.fulfill({ json: { number: 17, state: 'closed', title: 'Markdown', url: root,
      comments: replies.map(body => ({ author: 'helper', maintainer: true, body, createdAt: '2026-01-01' })),
    } });
    return true;
  });
  await page.click('#statusTab');
  await page.fill('[name=number]', '17');
  await page.click('#query [type=submit]');
  await page.waitForSelector('#result');
  assert.equal(await page.textContent('article pre code'), '**literal**');
  assert.equal(await page.textContent('article strong'), 'fix');
  assert.equal(await page.locator('article table td').count(), 2);
  assert.equal(await page.locator('article a').count(), 1);
  assert.equal(await page.locator('article img, article script').count(), 0);
  assert.match(await page.textContent('#comments'), /<script>alert\(1\)<\/script>/);
});
