import { formats, maxFiles, maxFileSize, maxTotal } from './file-policy.mjs';

const endpoint = '/v1/feedback/attachments';
const videoLimit = maxFileSize('video/mp4');

async function signature(file) {
  try {
    return String.fromCharCode(...new Uint8Array(await file.slice(0, 12).arrayBuffer()));
  } catch {
    throw new Error('attachment_unreadable');
  }
}

// Validate a whole selection before replacing the existing files or upload ticket.
export async function selectFiles(previous, additions) {
  if (previous.length + additions.length > maxFiles) throw new Error('attachment_count');
  const files = previous.slice();
  for (const file of additions) {
    if (files.some(f => f.file.name === file.name && f.file.size === file.size &&
        f.file.lastModified === file.lastModified)) throw new Error('attachment_duplicate');
    const ext = file.name.toLowerCase().match(/\.([^.]+)$/)?.[1];
    const format = [...formats].find(([, f]) => f.ext === (ext === 'jpeg' ? 'jpg' : ext));
    if (!format || file.size < 12 || !format[1].magic.test(await signature(file))) {
      throw new Error('attachment_type');
    }
    const type = format[0];
    const compress = file.size > maxFileSize(type);
    if (compress && type !== 'video/mp4') throw new Error('attachment_too_large');
    files.push({ file, type, compress });
  }
  const fixed = files.reduce((sum, f) => sum + (f.compress ? 0 : f.file.size), 0);
  if (fixed > maxTotal || (fixed === maxTotal && files.some(f => f.compress))) {
    throw new Error('attachment_too_large');
  }
  return files;
}

export async function request(path, method = 'GET', data, ticket) {
  const response = await fetch(path, {
    method, redirect: 'error', signal: AbortSignal.timeout(90000),
    headers: {
      ...(ticket && { Authorization: 'Bearer ' + ticket }),
      ...(data && { 'Content-Type': 'application/json' }),
    },
    body: data && JSON.stringify(data),
    keepalive: method === 'DELETE',
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'unavailable');
  return result;
}

function compress(file, budget, signal, report) {
  return new Promise((resolve, reject) => {
    if (!window.Worker) return reject(new Error('compression_unsupported'));
    const worker = new Worker('/feedback-video.js');
    function finish(copy, error) {
      signal.removeEventListener('abort', cancel);
      worker.terminate();
      if (error) reject(new Error(error));
      else resolve(copy);
    }
    const cancel = () => finish(null, 'cancelled');
    signal.addEventListener('abort', cancel, { once: true });
    worker.onerror = worker.onmessageerror = () => finish(null, 'compression_failed');
    worker.onmessage = ({ data }) => {
      if ('percent' in data) report(data.percent, data.attempt);
      else finish(data.copy, data.error);
    };
    worker.postMessage({ file, budget });
  });
}

function put(index, { blob, type }, ticket, signal, report) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const abort = () => xhr.abort();
    signal.addEventListener('abort', abort, { once: true });
    xhr.open('PUT', endpoint + '/' + index);
    xhr.setRequestHeader('Authorization', 'Bearer ' + ticket);
    xhr.setRequestHeader('Content-Type', type);
    xhr.responseType = 'json';
    xhr.timeout = 330000;
    xhr.upload.onprogress = event => report(event.loaded);
    xhr.onloadend = () => signal.removeEventListener('abort', abort);
    xhr.onabort = xhr.ontimeout = xhr.onerror = () => reject(new Error('attachment_interrupted'));
    xhr.onload = () => {
      if (xhr.status === 200 && xhr.response?.index === index && xhr.response.uploaded === true) resolve();
      else reject(new Error(xhr.response?.error || 'attachment_interrupted'));
    };
    // Send only bytes. The browser supplies Content-Length, never a multipart filename.
    xhr.send(blob);
  });
}

export class Batch {
  constructor(project, files) {
    this.project = project;
    this.files = files.map(f => ({ ...f, blob: f.compress ? null : f.file }));
    this.completed = 0;
    this.ticket = '';
  }

  async prepare(signal, report) {
    let remaining = maxTotal, pending = 0;
    for (const { blob } of this.files) {
      if (blob) remaining -= blob.size;
      else pending++;
    }
    for (const [index, entry] of this.files.entries()) {
      if (entry.manifest) continue;
      if (!entry.blob) {
        const budget = Math.min(videoLimit, Math.floor(remaining / pending));
        const progress = (percent, attempt) => report(attempt ? 'recompress' : 'compress', index, percent);
        progress(0);
        const blob = await compress(entry.file, budget, signal, progress);
        signal.throwIfAborted();
        if (!blob || blob.size > budget || blob.size < 12 ||
            !formats.get(entry.type).magic.test(await signature(blob))) throw new Error('compression_failed');
        entry.blob = blob;
        remaining -= blob.size;
        pending--;
      }
      signal.throwIfAborted();
      report('preparing', index);
      // Hash only bounded upload copies, one at a time.
      const digest = await crypto.subtle.digest('SHA-256', await entry.blob.arrayBuffer());
      signal.throwIfAborted();
      entry.manifest = {
        type: entry.type, size: entry.blob.size,
        sha256: Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join(''),
      };
    }
  }

  async upload(turnstileToken, signal, report) {
    if (!this.ticket) {
      report('starting');
      // Let the ticket response arrive even on cancel so we can remove the draft.
      const session = await request(endpoint, 'POST', {
        project: this.project, files: this.files.map(f => f.manifest), attachmentConsent: true, turnstileToken,
      });
      if (!/^[1-9]\d{0,14}\.[a-f0-9]{64}$/.test(session.uploadToken) ||
          !Number.isSafeInteger(session.expiresAt)) throw new Error('invalid_upload');
      this.ticket = session.uploadToken;
      this.expiresAt = session.expiresAt;
      if (signal.aborted) this.discard();
      signal.throwIfAborted();
    }
    const total = this.files.reduce((sum, f) => sum + f.blob.size, 0);
    let done = 0;
    for (const [index, file] of this.files.entries()) {
      if (index >= this.completed) {
        const progress = loaded => {
          if (!signal.aborted) report('uploading', index,
            Math.min(99, Math.floor((done + loaded) * 100 / total)), Math.floor(loaded * 100 / file.blob.size));
        };
        progress(0);
        await put(index, file, this.ticket, signal, progress);
        signal.throwIfAborted();
        this.completed++;
      }
      done += file.blob.size;
    }
  }

  discard() {
    if (this.ticket) request(endpoint, 'DELETE', null, this.ticket).catch(() => {});
    this.ticket = '';
    this.completed = 0;
  }
}
