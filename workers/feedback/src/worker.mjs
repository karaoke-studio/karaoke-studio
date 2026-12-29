import { createGitHub } from './github.mjs';
import { parseUpload } from './attachment-files.mjs';
import { createAttachments } from './attachments.mjs';
import { parseSubmission, Problem, projects } from './feedback.mjs';
import { strings } from './strings.mjs';

const hostname = 'feedback.lin-k.top';
const maxBodyBytes = 64 * 1024;
const languageData = JSON.stringify(strings).replaceAll('<', '\\u003c');
const headers = {
  'Cache-Control': 'no-store',
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
};

function json(data, status = 200) {
  return Response.json(data, {
    status, headers: { ...headers, ...(status === 429 && { 'Retry-After': '60' }) },
  });
}

function render(page, env, allowVideo = false) {
  if (!/^[\w-]{10,128}$/.test(env.TURNSTILE_SITE_KEY || '')) throw new Problem(503, 'not_configured');
  const nonce = crypto.randomUUID().replaceAll('-', '');
  const html = page.replaceAll('%%NONCE%%', nonce).replaceAll('%%SITEKEY%%', env.TURNSTILE_SITE_KEY)
    .replace('/* UI_STRINGS */ {}', () => languageData);
  return new Response(html, {
    headers: {
      ...headers,
      'Content-Type': 'text/html; charset=utf-8',
      'Content-Security-Policy': [
        "default-src 'none'", "connect-src 'self'", "base-uri 'none'", "form-action 'none'",
        "frame-ancestors 'none'", "frame-src https://challenges.cloudflare.com",
        `script-src 'nonce-${nonce}' https://challenges.cloudflare.com`, `style-src 'nonce-${nonce}'`,
        "img-src 'self' data:",
        ...(allowVideo ? ["worker-src 'self'"] : []),
      ].join('; '),
    },
  });
}

async function readJSON(request) {
  const type = request.headers.get('content-type')?.split(';')[0].trim().toLowerCase();
  if (type !== 'application/json') throw new Problem(415, 'json_required');
  if (!request.body) throw new Problem(400, 'invalid_json');
  if (Number(request.headers.get('content-length')) > maxBodyBytes) throw new Problem(413, 'too_large');
  const reader = request.body.getReader();
  const bytes = new Uint8Array(maxBodyBytes);
  let size = 0;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    if (size + value.length > maxBodyBytes) {
      await reader.cancel();
      throw new Problem(413, 'too_large');
    }
    bytes.set(value, size);
    size += value.length;
  }
  try {
    return JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes.subarray(0, size)));
  } catch {
    throw new Problem(400, 'invalid_json');
  }
}

async function verify(send, env, token, ip) {
  if (!env.TURNSTILE_SECRET_KEY) throw new Problem(503, 'not_configured');
  let result;
  try {
    const response = await send('https://challenges.cloudflare.com/turnstile/v0/siteverify', {
      method: 'POST', redirect: 'error', signal: AbortSignal.timeout(7000),
      body: new URLSearchParams({ secret: env.TURNSTILE_SECRET_KEY, response: token, remoteip: ip }),
    });
    if (!response.ok) throw new Error();
    result = await response.json();
  } catch {
    throw new Problem(503, 'verification_unavailable');
  }
  if (result?.success !== true || result.hostname !== hostname || result.action !== 'feedback') {
    throw new Problem(403, 'verification_failed');
  }
}

async function limit(binding, key) {
  if (!binding) throw new Problem(503, 'not_configured');
  if (!(await binding.limit({ key })).success) throw new Problem(429, 'rate_limited');
}

export function createWorker({ page, verification, browser = '', video }, send = fetch) {
  const form = page?.replace('/* BROWSER */', () => browser);
  const github = createGitHub(send);
  const attachments = createAttachments(send);
  return {
    async scheduled(_event, env) {
      await attachments.cleanup(env);
    },
    async fetch(request, env) {
      try {
        const url = new URL(request.url);
        const path = url.pathname;
        if (url.origin !== 'https://' + hostname) return json({ error: 'not_found' }, 404);
        if (path === '/' || path === '/verify' || path === '/health' || path === '/feedback-video.js') {
          if (request.method !== 'GET' && request.method !== 'HEAD') return json({ error: 'method' }, 405);
          if (path === '/health') return json({ service: 'lin-k-feedback', version: 1 });
          if (path === '/feedback-video.js') {
            return new Response(video, { headers: {
              ...headers, 'Content-Type': 'text/javascript; charset=utf-8',
              'Content-Security-Policy': "default-src 'none'",
              'Cross-Origin-Resource-Policy': 'same-origin',
            } });
          }
          return path === '/' ? render(form, env, true) : render(verification, env);
        }
        const detail = /^\/v1\/feedback\/(lin-k|sug)\/([1-9]\d{0,8})$/.exec(path);
        const batch = path === '/v1/feedback/attachments';
        const file = /^\/v1\/feedback\/attachments\/([0-4])$/.exec(path);
        if (!detail && !batch && !file && path !== '/v1/feedback') return json({ error: 'not_found' }, 404);
        const methods = detail ? ['GET'] : batch ? ['POST', 'DELETE'] : file ? ['PUT'] : ['POST'];
        if (!methods.includes(request.method)) return json({ error: 'method' }, 405);
        const origin = request.headers.get('origin');
        if (origin && origin !== url.origin) throw new Problem(403, 'invalid_origin');
        const ip = request.headers.get('cf-connecting-ip');
        if (!ip) throw new Problem(403, 'invalid_origin');
        await limit(env.REQUEST_LIMIT, ip);
        if (detail) {
          const pageNumber = url.searchParams.get('page') ?? '1';
          if (!/^[1-9]\d{0,3}$/.test(pageNumber)) throw new Problem(400, 'invalid_page');
          return json(await github.read(projects.get(detail[1]), env, Number(detail[2]), Number(pageNumber)));
        }
        // POST the manifest with one Turnstile challenge. Each subsequent PUT,
        // DELETE or final feedback POST carries the same Authorization: Bearer
        // ticket (never a query string). Legacy text submissions are unchanged.
        if (file) return json(await attachments.put(env, request, Number(file[1])));
        if (batch && request.method === 'DELETE') return json(await attachments.cancel(env, request));
        const input = await readJSON(request);
        if (batch) {
          const upload = parseUpload(input);
          await verify(send, env, upload.turnstileToken, ip);
          await limit(env.SUBMIT_LIMIT, ip);
          return json(await attachments.start(env, upload), 201);
        }
        const withAttachments = request.headers.has('Authorization');
        const { project, issue, turnstileToken } = parseSubmission(input, { withAttachments });
        if (withAttachments) {
          issue.body += await attachments.publish(env, request, project);
        } else {
          await verify(send, env, turnstileToken, ip);
          await limit(env.SUBMIT_LIMIT, ip);
        }
        return json(await github.submit(project, env, issue), 201);
      } catch (error) {
        // Never send upstream response bodies, request contents or secrets to logs or callers.
        if (error instanceof Problem) return json({ error: error.message }, error.status);
        return json({ error: 'internal_error' }, 500);
      }
    },
  };
}
