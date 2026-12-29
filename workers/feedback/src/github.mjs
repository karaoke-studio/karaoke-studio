import { Buffer } from 'node:buffer';
import { sign } from 'node:crypto';
import { marker, Problem } from './feedback.mjs';

const api = 'https://api.github.com';
const headers = {
  'Accept': 'application/vnd.github+json',
  'User-Agent': 'Lin-K-Feedback',
  'X-GitHub-Api-Version': '2026-03-10',
};

function appJWT(env) {
  const now = Math.floor(Date.now() / 1000);
  const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url');
  try {
    const id = env.GITHUB_APP_CLIENT_ID.trim();
    const key = env.GITHUB_APP_PRIVATE_KEY.replace(/\\r\\n|\\n/g, '\n').trim();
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

async function github(send, path, token, data, creating = false) {
  try {
    const response = await send(api + path, {
      method: data ? 'POST' : 'GET',
      headers: {
        ...headers, Authorization: 'Bearer ' + token,
        ...(data && { 'Content-Type': 'application/json' }),
      },
      body: data && JSON.stringify(data),
      redirect: 'error', signal: AbortSignal.timeout(10000),
    });
    if (response.status === 429 || (response.status === 403 &&
        (response.headers.has('Retry-After') || response.headers.get('X-RateLimit-Remaining') === '0'))) {
      throw new Problem(429, 'github_busy');
    }
    if (response.status === 401) throw new Problem(502, 'github_auth');
    if ([404, 410].includes(response.status) && !data && path.includes('/issues/')) {
      throw new Problem(404, 'not_found');
    }
    if (response.status === 403 || response.status === 410) throw new Problem(502, 'github_permission');
    if (response.status === 404) throw new Problem(502, 'github_installation');
    if (response.status === 422) throw new Problem(422, 'github_rejected');
    if (response.status !== (data ? 201 : 200)) throw new Error();
    return await response.json();
  } catch (error) {
    if (error instanceof Problem) throw error;
    // A lost response after POST is ambiguous. Never automatically re-send it.
    throw new Problem(502, creating ? 'submission_uncertain' : 'github_unavailable');
  }
}

export function createGitHub(send) {
  // Cache only completed token exchanges. Never share pending I/O across Worker requests.
  const sessions = new Map();

  async function connect(project, env) {
    const cached = sessions.get(project.id);
    if (cached?.until > Date.now() && cached.client === env.GITHUB_APP_CLIENT_ID) return cached;
    const jwt = appJWT(env);
    const installation = await github(send, `/repos/${project.repo}/installation`, jwt);
    if (!Number.isSafeInteger(installation.id) || !installation.app_slug ||
        installation.account?.login !== 'karaoke-studio' || installation.permissions?.issues !== 'write') {
      throw new Problem(502, 'github_permission');
    }
    const grant = await github(send, `/app/installations/${installation.id}/access_tokens`, jwt, {
      repository_ids: [project.id], permissions: { issues: 'write' },
    });
    if (!grant.token || grant.permissions?.issues !== 'write') throw new Problem(502, 'github_permission');
    const session = {
      client: env.GITHUB_APP_CLIENT_ID,
      until: Math.min(Date.now() + 5 * 60_000, Date.parse(grant.expires_at) - 60_000),
      bot: installation.app_slug + '[bot]', token: grant.token,
    };
    sessions.set(project.id, session);
    return session;
  }

  async function call(project, env, operation) {
    const session = await connect(project, env);
    try {
      // A repository can become private while a token is still valid.
      const repo = await github(send, `/repos/${project.repo}`, session.token);
      if (repo.id !== project.id || repo.full_name !== project.repo || repo.private !== false ||
          repo.archived || !repo.has_issues) throw new Problem(502, 'github_repository');
      return await operation(session, `/repos/${project.repo}/issues`);
    } catch (error) {
      if (error.message === 'github_auth' || error.message === 'github_permission') sessions.delete(project.id);
      throw error;
    }
  }

  return {
    submit(project, env, issue) {
      return call(project, env, async ({ token, bot }, path) => {
        const result = await github(send, path, token, issue, true);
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
