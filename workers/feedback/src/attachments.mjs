import { createHash, randomBytes } from 'node:crypto';
import { filename, matches, streamFile } from './attachment-files.mjs';
import { Problem, projects } from './feedback.mjs';
import { createConnection, github } from './github.mjs';

const storage = {
  repo: 'karaoke-studio/feedback-attachments', id: 1516130754, app: 'lin-k-feedback-attachments',
};
const marker = '<!-- lin-k-private-files:v1 -->';
const tagPattern = /^lin-k-feedback-[a-f0-9]{32}$/;
const sessionLifetime = 30 * 60_000;
const day = 86_400_000;
const claimName = 'finalize.json';
const hash = value => createHash('sha256').update(value).digest('hex');
const remove = { method: 'DELETE', missing: true };

function owned(release) {
  return Number.isSafeInteger(release?.id) && release.id > 0 && release.author?.login === storage.app + '[bot]' &&
    tagPattern.test(release.tag_name) && release.body?.startsWith(marker);
}

function expired(release) {
  if (!owned(release)) return false;
  if (!release.draft) return Date.now() - Date.parse(release.published_at) >= 30 * day;
  // Use the Worker's own session clock rather than the timestamp of a Git commit.
  try {
    const { expiresAt } = JSON.parse(release.body.slice(marker.length));
    return Number.isSafeInteger(expiresAt) && Date.now() - expiresAt >= day - sessionLifetime;
  } catch {
    return false;
  }
}

function uploadPath(id, name) {
  return '/releases/' + id + '/assets?name=' + name;
}

function readTicket(request) {
  const match = /^Bearer ([1-9]\d{0,14})\.([0-9a-f]{64})$/.exec(request.headers.get('Authorization') || '');
  if (!match) throw new Problem(403, 'invalid_upload');
  return { id: Number(match[1]), digest: hash(match[2]) };
}

// GitHub disallows duplicate asset names in a release. Reserve one fixed name
// before publishing OR cancelling so concurrent requests cannot post twice.
async function claim(api, id, action) {
  try {
    await api(uploadPath(id, claimName), JSON.stringify({ action }), { media: 'application/json' });
  } catch (error) {
    if (error.message === 'github_rejected') throw new Problem(409, 'upload_claimed');
    throw error;
  }
}

// Only administrator-controlled GitHub links are put in the public issue.
// Never copy the original file name, draft body, bearer token or a signed CDN URL.
function links(release, files) {
  const base = 'https://github.com/' + storage.repo + '/releases/download/' + release.tag_name + '/';
  return '\n\n### 私有附件（仅授权维护者可访问，保留 30 天）\n\n' +
    files.map((file, i) => {
      const name = filename(file, i);
      return '- [' + name + '](' + base + name + ')';
    }).join('\n');
}

export function createAttachments(send) {
  const connect = createConnection(send, 'contents');
  function withStorage(env, run) {
    return connect(storage, env.ATTACHMENTS_APP_CLIENT_ID, env.ATTACHMENTS_APP_PRIVATE_KEY,
      ({ token }, base) => run((path, data, options) => github(send, base + path, token, data, options)));
  }

  // A private draft holds the upload manifest and a hash of a short-lived
  // bearer secret. No Worker-local session state or extra storage is needed.
  function session(env, request, run) {
    const ticket = readTicket(request);
    return withStorage(env, async api => {
      const release = await api('/releases/' + ticket.id, undefined, { missing: true });
      if (!owned(release) || release.id !== ticket.id || !release.draft) throw new Problem(403, 'invalid_upload');
      const manifest = JSON.parse(release.body.slice(marker.length));
      if (manifest.digest !== ticket.digest) throw new Problem(403, 'invalid_upload');
      if (!(manifest.expiresAt > Date.now())) throw new Problem(410, 'upload_expired');
      if (release.assets.some(a => a.name === claimName)) throw new Problem(409, 'upload_claimed');
      return run(api, release, manifest);
    });
  }

  return {
    start(env, { project, files }) {
      return withStorage(env, async api => {
        const secret = randomBytes(32).toString('hex');
        const tag = 'lin-k-feedback-' + randomBytes(16).toString('hex');
        const expiresAt = Date.now() + sessionLifetime;
        const release = await api('/releases', {
          tag_name: tag, target_commitish: 'main', name: tag, draft: true, prerelease: true,
          body: marker + '\n' + JSON.stringify({ project, files, expiresAt, digest: hash(secret) }),
        });
        if (!owned(release) || release.tag_name !== tag || !release.draft) throw new Problem(502, 'attachment_storage');
        return { uploadToken: release.id + '.' + secret, expiresAt };
      });
    },

    put(env, request, index) {
      return session(env, request, async (api, release, { files }) => {
        const file = files[index];
        if (!file) throw new Problem(400, 'invalid_attachment');
        const name = filename(file, index);
        const existing = release.assets.find(asset => asset.name === name);
        // A previous response may have been lost after GitHub committed the file.
        if (matches(existing, file, index)) return { index, uploaded: true };
        if (existing) {
          // GitHub can leave an empty "starter" after an interrupted upload.
          // Don't race a slow PUT or replace a completed, mismatched asset.
          if (existing.state !== 'starter' || existing.size !== 0 ||
              existing.uploader?.login !== storage.app + '[bot]' || !Number.isSafeInteger(existing.id) ||
              !(Date.now() - Date.parse(existing.created_at) > 6 * 60_000)) {
            throw new Problem(409, 'attachment_conflict');
          }
          await api('/releases/assets/' + existing.id, undefined, remove);
        }
        const asset = await streamFile(request, file, body =>
          api(uploadPath(release.id, name), body, { media: file.type }));
        if (!matches(asset, file, index)) {
          if (asset.name === name && Number.isSafeInteger(asset.id)) await api('/releases/assets/' + asset.id, undefined, remove);
          throw new Problem(422, 'attachment_mismatch');
        }
        return { index, uploaded: true };
      });
    },

    publish(env, request, project) {
      return session(env, request, async (api, release, manifest) => {
        if (projects.get(manifest.project) !== project) throw new Problem(403, 'invalid_upload');
        const { files } = manifest;
        if (release.assets.length !== files.length ||
            !files.every((file, i) => release.assets.some(asset => matches(asset, file, i)))) {
          throw new Problem(409, 'attachments_incomplete');
        }
        await claim(api, release.id, 'publish');
        const result = await api('/releases/' + release.id, {
          draft: false, prerelease: true, make_latest: 'false', body: marker,
        }, { method: 'PATCH' });
        if (!owned(result) || result.draft || result.tag_name !== release.tag_name ||
            !files.every((file, i) => result.assets.some(asset => matches(asset, file, i)))) {
          throw new Problem(502, 'attachment_storage');
        }
        return links(result, files);
      });
    },

    cancel(env, request) {
      return session(env, request, async (api, release) => {
        await claim(api, release.id, 'cancel');
        await api('/releases/' + release.id, undefined, remove);
        return { cancelled: true };
      });
    },

    cleanup(env) {
      return withStorage(env, async api => {
        // Scan the oldest releases on every tick, and rotate through intermediate
        // pages to collect abandoned drafts even with many recent submissions.
        // Read before deleting so pagination cannot skip or duplicate an item.
        const pagination = {};
        const list = page => '/releases?per_page=10&page=' + page;
        const releases = await api(list(1), undefined, { pagination });
        const last = pagination.last;
        if (Number.isSafeInteger(last) && last > 1) {
          const pages = new Set([last, last - 1, 2 + Math.floor(Date.now() / 3600_000) % (last - 1)]);
          for (const page of pages) {
            if (page !== 1) releases.push(...await api(list(page)));
          }
        }
        // Bound the number of writes and stay below the Free subrequest limit.
        let removed = 0;
        for (const release of releases) {
          if (!expired(release)) continue;
          await api('/releases/' + release.id, undefined, remove);
          if (!release.draft) await api('/git/refs/tags/' + release.tag_name, undefined, remove);
          if (++removed >= 10) return;
        }
      });
    },
  };
}
