import { Buffer } from 'node:buffer';
import { sign } from 'node:crypto';
import { marker, Problem } from './feedback.mjs';

const api = 'https://api.github.com';
const headers = {
  'Accept': 'application/vnd.github+json',
  'User-Agent': 'Lin-K-Feedback',
  'X-GitHub-Api-Version': '2026-03-10',
};

function appJWT(client, privateKey) {
  const now = Math.floor(Date.now() / 1000);
  const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url');
  try {
    const id = client.trim();
    const key = privateKey.replace(/\\r\\n|\\n/g, '\n').trim();
    // Accept the GitHub PEM as downloaded, including dashboard-normalized whitespace.
    const match = /^-----BEGIN (RSA )?PRIVATE KEY-----\s*([A-Za-z0-9+/=\s]+?)\s*-----END \1PRIVATE KEY-----$/.exec(key);
    if (!id || !match) throw new Error();
    const payload = encode({ alg: 'RS256', typ: 'JWT' }) + '.' +
      encode({ iss: id, iat: now - 60, exp: now + 480 });
    const signature = sign('RSA-SHA256', Buffer.from(payload), {
      key: Buffer.from(match[2].replace(/\s/g, ''), 'base64'),
      format: 'der', type: match[1] ? 'pkcs1' : 'pkcs8',
    });
    return payload + '.' + signature.toString('base64url');
  } catch {
    throw new Problem(503, 'app_configuration');
  }
}

// Uploads are always directed to GitHub's uploads host. Never follow a redirect
// with installation credentials, even if a GitHub response supplies a URL.
export async function github(send, path, token, data, {
  creating = false, method = data ? 'POST' : 'GET', media, missing = false, pagination,
} = {}) {
  try {
    const response = await send((media ? 'https://uploads.github.com' : api) + path, {
      method,
      headers: {
        ...headers, Authorization: 'Bearer ' + token,
        ...(data && { 'Content-Type': media || 'application/json' }),
      },
      body: media ? data : data && JSON.stringify(data),
      redirect: 'error', signal: AbortSignal.timeout(media ? 300_000 : 10_000),
    });
    if (response.status === 429 || (response.status === 403 &&
        (response.headers.has('Retry-After') || response.headers.get('X-RateLimit-Remaining') === '0'))) {
      throw new Problem(429, 'github_busy');
    }
    if (response.status === 401) throw new Problem(502, 'github_auth');
    if (missing && response.status === 404) return null;
    if ([404, 410].includes(response.status) && !data && path.includes('/issues/')) {
      throw new Problem(404, 'not_found');
    }
    if (response.status === 403 || response.status === 410) throw new Problem(502, 'github_permission');
    if (response.status === 404) throw new Problem(502, 'github_installation');
    if (response.status === 422) throw new Problem(422, 'github_rejected');
    if (method === 'DELETE' && response.status === 204) return;
    if (response.status !== (method === 'POST' ? 201 : 200)) throw new Error();
    if (pagination) {
      const last = response.headers.get('Link')?.match(/<([^>]+)>;\s*rel="last"/);
      // Read the page index only. Never use a response URL as a fetch target.
      pagination.last = last ? Number(new URL(last[1]).searchParams.get('page')) : 1;
    }
    return await response.json();
  } catch (error) {
    if (error instanceof Problem) throw error;
    // A lost response after POST is ambiguous. Never automatically re-send it.
    throw new Problem(502, creating ? 'submission_uncertain' : 'github_unavailable');
  }
}

export function createConnection(send, permission) {
  // Cache only completed token exchanges. Never share pending I/O across Worker requests.
  const sessions = new Map();

  async function connect(project, client, key) {
    const cached = sessions.get(project.id);
    if (cached?.until > Date.now() && cached.client === client) return cached;
    const jwt = appJWT(client, key);
    const installation = await github(send, `/repos/${project.repo}/installation`, jwt);
    if (!Number.isSafeInteger(installation.id) || !installation.app_slug ||
        installation.account?.login !== 'karaoke-studio' || installation.permissions?.[permission] !== 'write' ||
        (project.app && installation.app_slug !== project.app)) {
      throw new Problem(502, 'github_permission');
    }
    const grant = await github(send, `/app/installations/${installation.id}/access_tokens`, jwt, {
      repository_ids: [project.id], permissions: { [permission]: 'write' },
    });
    if (!grant.token || grant.permissions?.[permission] !== 'write') throw new Problem(502, 'github_permission');
    const session = {
      client,
      until: Math.min(Date.now() + 5 * 60_000, Date.parse(grant.expires_at) - 60_000),
      bot: installation.app_slug + '[bot]', token: grant.token,
    };
    sessions.set(project.id, session);
    return session;
  }

  return async (project, client, key, operation) => {
    const session = await connect(project, client, key);
    try {
      // Recheck identity and visibility on every request, even with a cached grant.
      const repo = await github(send, `/repos/${project.repo}`, session.token);
      if (repo.id !== project.id || repo.full_name !== project.repo || repo.private !== (permission === 'contents') ||
          repo.archived || repo.disabled || (permission === 'issues' && !repo.has_issues)) {
        throw new Problem(502, 'github_repository');
      }
      return await operation(session, `/repos/${project.repo}`, repo);
    } catch (error) {
      if (error.message === 'github_auth' || error.message === 'github_permission') sessions.delete(project.id);
      throw error;
    }
  };
}

export function createGitHub(send) {
  const connect = createConnection(send, 'issues');
  const call = (project, env, operation) => connect(project, env.GITHUB_APP_CLIENT_ID, env.GITHUB_APP_PRIVATE_KEY,
    (session, base) => operation(session, base + '/issues'));

  return {
    submit(project, env, issue) {
      return call(project, env, async ({ token, bot }, path) => {
        const result = await github(send, path, token, issue, { creating: true });
        if (!Number.isSafeInteger(result.number) || result.number < 1 || result.user?.login !== bot) {
          throw new Problem(502, 'submission_uncertain');
        }
        return { number: result.number, url: `https://github.com/${project.repo}/issues/${result.number}` };
      });
    },
    read(project, env, number, page) {
      return call(project, env, async ({ token, bot }, path) => {
        const issue = await github(send, `${path}/${number}`, token);
        if (issue.pull_request || issue.user?.login !== bot || !issue.body?.startsWith(marker)) {
          throw new Problem(404, 'not_found');
        }
        const comments = issue.comments
          ? await github(send, `${path}/${number}/comments?per_page=20&page=${page}`, token)
          : [];
        return {
          number, title: issue.title, state: issue.state, updatedAt: issue.updated_at,
          url: `https://github.com/${project.repo}/issues/${number}`,
          nextPage: page * 20 < issue.comments ? page + 1 : null,
          comments: comments.map(comment => ({
            author: comment.user?.login || 'ghost',
            maintainer: ['OWNER', 'MEMBER', 'COLLABORATOR'].includes(comment.author_association),
            body: comment.body || '', createdAt: comment.created_at,
          })),
        };
      });
    },
  };
}
