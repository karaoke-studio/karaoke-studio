import { issueMarkdown, ticks } from './markdown.mjs';

// The caller never supplies a GitHub repository name, API path or token scope.
export const projects = new Map([
  ['lin-k', { name: 'Lin-K', repo: 'karaoke-studio/karaoke-studio', id: 1209503555 }],
  ['sug', { name: 'SUG', repo: 'karaoke-studio/StrangeUtaGame', id: 1211491378 }],
]);
export const marker = '<!-- lin-k-feedback:v1 -->';

export class Problem extends Error {
  constructor(status, code) {
    super(code);
    this.status = status;
  }
}

const limits = {
  title: 120,
  description: 6000,
  version: 60,
  platform: 100,
  logs: 8000,
  attachmentUrl: 1000,
  turnstileToken: 2048,
};
const allowed = new Set([...Object.keys(limits), 'project', 'type', 'publicConsent', 'publicContact', 'publicNickname']);

// Best effort only. The user must explicitly approve publication of the report.
function redactSecrets(text) {
  return text
    .replace(/(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{12,}/g, '[已隐藏]')
    .replace(/\b(?:bearer|basic)\s+[\w.+=/-]+/gi, '[已隐藏]')
    .replace(/(\b(?:password|passwd|token|access_token|api[_-]?key|secret|cookie|authorization)\b["']?\s*[:=]\s*)[^\n]*/gi, '$1[已隐藏]')
    .replace(/((?:[A-Z]:[\\/]Users[\\/]|\/(?:home|Users)\/))[^\\/\n]+/gi, '$1[用户]');
}

export function redact(text) {
  return redactSecrets(text).replace(/[\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+/g, '[邮箱]');
}

// Only the explicitly public contact may contain a literal email address.
export function contactError(raw) {
  if (raw === undefined) return 'contact_required';
  if (typeof raw !== 'string' || raw.length > 254 || /[\p{Cc}\p{Cs}\u2028-\u202e\u2066-\u2069]/u.test(raw)) {
    return 'invalid_contact';
  }
  if (!/[^\s\p{Cf}]/u.test(raw)) return 'contact_required';
  const normalized = raw.normalize('NFKC');
  if (/-----BEGIN [A-Z ]*PRIVATE KEY-----/.test(normalized) || redactSecrets(normalized) !== normalized) {
    return 'invalid_contact';
  }
  return '';
}

function textBlock(text) {
  // An indented block keeps untrusted Markdown, mentions and images inert.
  return text.split('\n').map(line => '    ' + line).join('\n');
}

export function parseSubmission(input, { withAttachments = false } = {}) {
  if (!input || typeof input !== 'object' || Array.isArray(input) ||
      Object.keys(input).some(key => !allowed.has(key))) {
    throw new Problem(400, 'invalid_fields');
  }
  const project = projects.get(input.project);
  if (!project || !['bug', 'feature'].includes(input.type)) {
    throw new Problem(400, 'invalid_target');
  }
  if (input.publicConsent !== true) throw new Problem(400, 'consent_required');
  // Accept already-open forms that used the old public nickname field.
  const legacy = Object.hasOwn(input, 'publicNickname');
  if (legacy && Object.hasOwn(input, 'publicContact')) throw new Problem(400, 'invalid_contact');
  const contact = legacy ? input.publicNickname : input.publicContact;
  const error = contactError(contact);
  if (error) throw new Problem(400, error);
  const publicContact = contact.trim();
  const values = {};
  for (const [key, limit] of Object.entries(limits)) {
    const raw = input[key] === undefined ? '' : input[key];
    if (typeof raw !== 'string' || raw.length > limit ||
        /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\u202a-\u202e\u2066-\u2069]/.test(raw) ||
        /-----BEGIN [A-Z ]*PRIVATE KEY-----/.test(raw)) {
      throw new Problem(400, 'invalid_fields');
    }
    values[key] = raw.replace(/\r\n?/g, '\n').trim();
  }
  const { title, description, version, platform, logs, attachmentUrl, turnstileToken } = values;
  if (title.length < 3 || description.length < 8 || [title, version, platform].some(t => /[\n\t]/.test(t))) {
    throw new Problem(400, 'invalid_fields');
  }
  if (!withAttachments && !turnstileToken) throw new Problem(403, 'verification_required');
  if (withAttachments && turnstileToken) throw new Problem(400, 'invalid_fields');
  const kind = input.type === 'bug' ? '问题反馈' : '功能建议';
  const sections = [marker, '### ' + kind];
  // A code span keeps Markdown and @mentions inert without changing the address.
  const mark = ticks(publicContact, 1);
  sections.push('**联系方式（自填）** ' + mark + ' ' + publicContact + ' ' + mark);
  sections.push(issueMarkdown(redact(description)));
  const info = [version && '软件版本  ' + version, platform && '运行环境  ' + platform].filter(Boolean);
  if (info.length) sections.push('### 环境', textBlock(redact(info.join('\n'))));
  if (logs) sections.push('### 诊断日志', textBlock(redact(logs)));
  if (attachmentUrl) {
    let link;
    try { link = new URL(attachmentUrl); } catch { throw new Problem(400, 'invalid_link'); }
    if (!attachmentUrl.startsWith('https://') || link.protocol !== 'https:' || link.username || link.password ||
        /[\s<>\\]/.test(attachmentUrl) || redact(attachmentUrl) !== attachmentUrl) {
      throw new Problem(400, 'invalid_link');
    }
    // Never fetch links supplied by users or embed remote content.
    sections.push('### 用户提供的附件链接', textBlock(attachmentUrl));
  }
  const body = sections.join('\n\n');
  if (body.length > 60000) throw new Problem(400, 'invalid_fields');
  return {
    project, turnstileToken,
    issue: {
      title: `[${project.name} · ${kind}] ${redact(title).replaceAll('@', '＠')}`,
      body,
    },
  };
}
