import { Problem, projects } from './feedback.mjs';
import { formats, maxFiles, maxFileSize, maxTotal } from './file-policy.mjs';

// The client retains file names and paths. Only an ordered manifest is sent.
export function parseUpload(input) {
  if (!input || Object.keys(input).some(k => !['project', 'files', 'attachmentConsent', 'turnstileToken'].includes(k))
      || !projects.has(input.project)) throw new Problem(400, 'invalid_fields');
  if (input.attachmentConsent !== true) throw new Problem(400, 'consent_required');
  const { turnstileToken, project, files } = input;
  if (typeof turnstileToken !== 'string' || !/^[!-~]{1,2048}$/.test(turnstileToken)) {
    throw new Problem(403, 'verification_required');
  }
  if (!Array.isArray(files) || !files.length || files.length > maxFiles) throw new Problem(400, 'attachment_count');
  let total = 0;
  for (const file of files) {
    if (!file || Object.keys(file).some(k => !['type', 'size', 'sha256'].includes(k)) ||
        !Number.isSafeInteger(file.size) || file.size < 12 ||
        typeof file.sha256 !== 'string' || !/^[0-9a-f]{64}$/.test(file.sha256)) {
      throw new Problem(400, 'invalid_attachment');
    }
    if (!formats.has(file.type)) throw new Problem(415, 'attachment_type');
    total += file.size;
    if (file.size > maxFileSize(file.type) || total > maxTotal) {
      throw new Problem(413, 'attachment_too_large');
    }
  }
  return { turnstileToken, project, files };
}

export function filename(file, index) {
  return 'attachment-' + (index + 1) + '.' + formats.get(file.type).ext;
}

export function matches(asset, file, index) {
  return asset?.state === 'uploaded' && asset.name === filename(file, index) &&
    asset.size === file.size && asset.digest === 'sha256:' + file.sha256;
}

// Inspect only the signature. Forward the rest via the runtime's native stream.
// FixedLengthStream enforces the declared byte count and gives GitHub Content-Length.
export async function streamFile(request, file, send) {
  if (!request.body || request.headers.get('Content-Length') !== String(file.size) ||
      request.headers.has('Content-Encoding')) throw new Problem(400, 'attachment_length');
  if (request.headers.get('Content-Type') !== file.type) throw new Problem(415, 'attachment_type');
  const reader = request.body.getReader();
  const chunks = [];
  let prefix = '';
  try {
    while (prefix.length < 12) {
      const { value, done } = await reader.read();
      if (done) throw new Problem(400, 'attachment_length');
      chunks.push(value);
      prefix += String.fromCharCode(...value.subarray(0, 12 - prefix.length));
    }
  } finally {
    reader.releaseLock();
  }
  if (!formats.get(file.type).magic.test(prefix)) throw new Problem(415, 'attachment_type');
  const { readable, writable } = new FixedLengthStream(file.size);
  const pump = async () => {
    const writer = writable.getWriter();
    try {
      for (const chunk of chunks) await writer.write(chunk);
    } finally {
      writer.releaseLock();
    }
    await request.body.pipeTo(writable);
  };
  try {
    const [result] = await Promise.all([send(readable), pump()]);
    return result;
  } catch (error) {
    if (error instanceof Problem) throw error;
    throw new Problem(502, 'attachment_interrupted');
  }
}
