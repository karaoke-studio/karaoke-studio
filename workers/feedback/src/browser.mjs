import { Batch, request, selectFiles } from './browser-upload.mjs';
import { formats, maxFiles, MiB } from './file-policy.mjs';
import { contactError, parseSubmission } from './feedback.mjs';
import { initMarkdown, renderMarkdown } from './browser-markdown.mjs';

const byId = id => document.getElementById(id);
const send = byId('send'), query = byId('query');
if (matchMedia('(max-width: 359px)').matches) byId('challenge').dataset.size = 'compact';
const language = byId('language');
const preferred = navigator.language.split('-')[0];
language.value = ['zh','ja','en'].includes(preferred) ? preferred : 'en';
function t(key) {
  return (Object.hasOwn(strings, key) ? strings[key] : strings.unavailable)[language.selectedIndex];
}
function label(el, key, number) {
  el.dataset.text = key;
  el.dataset.number = number ?? '';
  el.textContent = key ? t(key).replace('{n}', el.dataset.number) : '';
}
function updateHints() {
  const kind = send.elements.type.value;
  send.elements.title.placeholder = t(kind + 'Title');
  send.elements.description.placeholder = t(kind + 'Hint');
  byId('writingGuide').textContent = t(kind + 'Guide');
  byId('fileSuggestion').textContent = t(kind + 'Files');
}
const contact = send.elements.publicContact;
function validateContact() {
  const error = contactError(contact.value);
  contact.setCustomValidity(error ? t(error) : '');
}
contact.oninput = () => {
  send.elements.publicConsent.checked = false;
  validateContact();
};
function translate() {
  document.documentElement.lang = language.value === 'zh' ? 'zh-CN' : language.value;
  document.title = 'Lin-K · ' + t('center');
  language.setAttribute('aria-label', t('language'));
  document.querySelectorAll('[data-text]').forEach(el => label(el, el.dataset.text, el.dataset.number));
  document.querySelectorAll('[data-hint]').forEach(el => el.placeholder = t(el.dataset.hint));
  document.querySelectorAll('[data-format]').forEach(el => {
    const key = el.dataset.format;
    el.title = t(key === 'link' ? 'mdLink' : key);
    el.setAttribute('aria-label', el.title);
  });
  byId('tools').setAttribute('aria-label', t('tools'));
  byId('preview').setAttribute('aria-label', t('previewName'));
  byId('preview').dataset.empty = t('emptyPreview');
  document.querySelector('nav').setAttribute('aria-label', t('center'));
  validateContact();
  updateHints();
  updateCounts();
  updateRows();
}
language.onchange = translate;
send.elements.type.onchange = updateHints;
function notify(key, number) {
  label(byId('notice'), key, number);
  if (key) byId('notice').focus({preventScroll:false});
}

function updateCounts() {
  byId('writingGuide').hidden = !send.elements.description.value;
  for (const name of ['title', 'description', 'logs']) {
    const field = send.elements[name];
    const count = byId(name + 'Count');
    const limitKey = { title: 'titleLimit', description: 'detailsLimit', logs: 'logsLimit' }[name];
    count.textContent = field.value ? field.value.length + ' / ' + field.maxLength : t(limitKey);
    count.title = t(limitKey);
  }
}
send.addEventListener('input', updateCounts);
byId('fill').onclick = () => {
  // The browser cannot reliably detect the installed desktop app version.
  const ua = navigator.userAgent;
  const os = /Android/.test(ua) ? 'Android' : /iPhone|iPad|iPod/.test(ua) ? 'iOS' :
    navigator.userAgentData?.platform || ['Windows', 'Macintosh', 'Linux'].find(name => ua.includes(name));
  const platform = send.elements.platform;
  if (os) platform.value = os === 'Macintosh' ? 'macOS' : os;
  platform.focus();
};

function renderTab() {
  if (active && location.hash === '#status') history.replaceState(null, '', '#new');
  const search = location.hash === '#status';
  (search ? query : send).after(byId('notice'));
  if (search) loadRecent();
  else current = '';
  byId('compose').hidden = search;
  byId('lookup').hidden = !search;
  byId(search ? 'statusTab' : 'newTab').setAttribute('aria-current', 'page');
  byId(search ? 'newTab' : 'statusTab').removeAttribute('aria-current');
  notify('');
}
// Shared draft links stay in the URL fragment. Consent and submission always require user action.
const draft = new URLSearchParams(location.hash.slice(1));
for (const name of ['project', 'type', 'title', 'description']) {
  const field = send.elements.namedItem(name);
  const value = draft.get(name);
  if (value && (field.matches('select') ? [...field.options].some(o => o.value === value) : value.length <= field.maxLength)) {
    field.value = value;
  }
}
if (draft.has('project')) history.replaceState(null, '', '#new');
addEventListener('hashchange', renderTab);

const storageKey = 'lin-k.feedback.recent';
function recent() {
  try {
    return (localStorage.getItem(storageKey) || '').split(',')
      .filter(key => /^(lin-k|sug)\/[1-9]\d{0,8}$/.test(key)).slice(0, 10);
  } catch { return []; }
}
function loadRecent() {
  const keys = recent(), select = byId('recent');
  byId('receipts').hidden = !keys.length;
  select.length = 1;
  for (const key of keys) {
    const [project, number] = key.split('/');
    select.add(new Option((project === 'lin-k' ? 'Lin-K' : 'SUG') + ' #' + number, key));
  }
  const key = query.elements.project.value + '/' + query.elements.number.value;
  select.value = keys.includes(key) ? key : '';
}
function remember(key) {
  try {
    localStorage.setItem(storageKey, [key, ...recent().filter(k => k !== key)].slice(0, 10).join(','));
  } catch { /* The visible receipt and manual lookup still work. */ }
}
byId('recent').onchange = event => {
  if (!event.target.value) return;
  const [project, number] = event.target.value.split('/');
  query.elements.project.value = project;
  query.elements.number.value = number;
  showFeedback(project, number);
};
byId('clear').onclick = () => {
  try {
    localStorage.removeItem(storageKey);
    loadRecent();
    notify('cleared');
  } catch { notify('clearFailed'); }
};
function resetLookup() {
  current = '';
  byId('recent').value = '';
  byId('result').hidden = true;
  notify('');
}
query.elements.project.onchange = query.elements.number.oninput = resetLookup;

let current = '';
async function showFeedback(project, number, page = 1, submitted = false) {
  const key = project + '/' + number;
  const result = byId('result'), comments = byId('comments'), more = byId('more');
  current = key;
  byId('recent').value = recent().includes(key) ? key : '';
  if (!submitted) notify('');
  if (page === 1) {
    result.hidden = true;
    comments.replaceChildren();
  }
  more.disabled = true;
  query.querySelector('[type=submit]').disabled = true;
  try {
    const item = await request('/v1/feedback/' + key + '?page=' + page);
    if (current !== key) return;
    label(byId('state'), item.state === 'closed' ? 'closed' : 'open');
    byId('subject').textContent = '#' + item.number + '  ' + item.title;
    byId('github').href = item.url;
    if (page === 1 && !item.comments.length) {
      const empty = document.createElement('span');
      label(empty, 'noReplies');
      comments.append(empty);
    }
    for (const reply of item.comments) {
      const article = document.createElement('article');
      const meta = document.createElement('small'), body = document.createElement('div');
      if (reply.maintainer) {
        const member = document.createElement('span');
        label(member, 'member');
        meta.append(member, ' · ');
      }
      meta.append(reply.author + ' · ' + new Date(reply.createdAt).toLocaleString());
      body.className = 'markdown';
      renderMarkdown(body, reply.body);
      article.append(meta, body);
      comments.append(article);
    }
    more.hidden = !item.nextPage;
    more.onclick = () => showFeedback(project, number, item.nextPage);
    result.hidden = false;
  } catch (error) {
    if (current !== key) return;
    if (submitted) notify('sentPending', number);
    else notify(error instanceof TypeError || error instanceof SyntaxError ? 'network' : error.message);
  } finally {
    more.disabled = false;
    query.querySelector('[type=submit]').disabled = false;
  }
}
query.onsubmit = event => {
  event.preventDefault();
  showFeedback(query.elements.project.value, query.elements.number.value);
};

let files = [], batch = null, active = null, checking = false;
let screenshotNumber = 0;
const drop = byId('drop');
const apple = /^(Mac|iPhone|iPad|iPod)/i.test(navigator.userAgentData?.platform || navigator.platform);
label(byId('pasteHint'), 'pasteHint', apple ? '⌘V' : 'Ctrl+V');
const picker = byId('picker'), consent = byId('attachmentConsent');
const cancel = byId('cancel'), publish = byId('publish');
const sizeText = n => n < 1024 ? n + ' B' : n < MiB ? (n / 1024).toFixed(1) + ' KiB' : (n / MiB).toFixed(1) + ' MiB';

function updateRows() {
  let bytes = 0;
  for (const [index, entry] of files.entries()) {
    const row = byId('files').children[index];
    const copy = batch?.files[index].blob;
    bytes += (copy || entry.file).size;
    row.querySelector('.size').textContent = sizeText(entry.file.size) +
      (entry.compress && copy ? ' → ' + sizeText(copy.size) : '');
    const remove = row.querySelector('button');
    remove.title = t('remove');
    remove.setAttribute('aria-label', t('remove') + ' ' + entry.file.name);
  }
  byId('summary').textContent = files.length ? '  ' + files.length + ' / ' + maxFiles + ' · ' + sizeText(bytes) : '';
}

function rowStates(failed = -1) {
  updateRows();
  for (const [index, entry] of files.entries()) {
    const status = byId('files').children[index].querySelector('.status');
    const uploaded = index < (batch?.completed ?? 0);
    status.classList.toggle('done', uploaded);
    label(status, uploaded ? 'uploaded' : failed === index ? 'fileFailed' :
      entry.compress && !batch?.files[index].blob ? 'needsCompression' : 'ready');
  }
}

// Keep only a small first frame, without object URLs or any network access.
async function drawThumbnail(canvas, file) {
  let image;
  try {
    image = await createImageBitmap(file);
    if (!canvas.isConnected) return;
    canvas.width = 128;
    canvas.height = 80;
    const scale = Math.min(canvas.width / image.width, canvas.height / image.height);
    const w = image.width * scale, h = image.height * scale;
    const ctx = canvas.getContext('2d');
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(image, (canvas.width - w) / 2, (canvas.height - h) / 2, w, h);
  } catch {
    canvas.remove(); // Preview support does not determine whether a file can be uploaded.
  } finally {
    image?.close();
  }
}

function fileRow(entry) {
  const row = document.createElement('li'), name = document.createElement('bdi');
  row.className = 'file';
  if (entry.type.startsWith('image/')) {
    const canvas = document.createElement('canvas');
    canvas.setAttribute('aria-hidden', 'true');
    row.append(canvas);
    drawThumbnail(canvas, entry.file);
  }
  name.textContent = name.title = entry.file.name;
  const size = document.createElement('small'), status = document.createElement('small');
  size.className = 'size';
  status.className = 'status';
  const remove = document.createElement('button');
  remove.type = 'button';
  remove.textContent = '×';
  remove.onclick = () => setFiles(files.filter(f => f !== entry));
  row.append(name, size, status, remove);
  return row;
}

function setFiles(selection) {
  batch?.discard();
  batch = null;
  const list = byId('files');
  const rows = new Map(files.map((entry, index) => [entry, list.children[index]]));
  files = selection;
  if (!files.length) screenshotNumber = 0;
  consent.checked = false;
  consent.required = files.length > 0;
  byId('private').hidden = !files.length;
  byId('browse').disabled = files.length >= maxFiles;
  label(byId('fileError'), '');
  notify('');
  list.replaceChildren(...files.map(entry => rows.get(entry) ?? fileRow(entry)));
  idle();
}

async function addFiles(additions) {
  if (active || checking || !additions.length || byId('compose').hidden) return;
  checking = true;
  byId('fields').disabled = publish.disabled = true;
  try {
    setFiles(await selectFiles(files, additions));
    return true;
  } catch (error) {
    label(byId('fileError'), error.message);
  } finally {
    checking = false;
    byId('fields').disabled = publish.disabled = false;
    drop.scrollIntoView({ block: 'nearest' });
  }
}
drop.addEventListener('paste', async event => {
  if (active || checking || byId('compose').hidden) return;
  const images = [...(event.clipboardData?.files ?? [])].filter(file => file.type.startsWith('image/'));
  if (!images.length) return;
  event.preventDefault();
  // The browse button is temporarily disabled during validation. Keep subsequent pastes here.
  drop.focus({ preventScroll: true });
  if (images.some(file => !formats.has(file.type))) return label(byId('fileError'), 'attachment_type');
  const additions = images.map((file, index) => {
    const number = String(screenshotNumber + index + 1).padStart(3, '0');
    const name = t('screenshot').replace('{n}', number) + '.' + formats.get(file.type).ext;
    return new File([file], name, { type: file.type });
  });
  if (await addFiles(additions)) screenshotNumber += additions.length;
});
byId('browse').onclick = () => picker.click();
picker.onchange = () => {
  const additions = [...picker.files];
  picker.value = '';
  addFiles(additions);
};
send.elements.project.onchange = () => setFiles(files);
document.addEventListener('dragover', event => {
  if (!event.dataTransfer.types.includes('Files')) return;
  event.preventDefault();
  if (!active && !checking) drop.classList.add('active');
});
document.addEventListener('dragleave', event => {
  if (!event.relatedTarget) drop.classList.remove('active');
});
document.addEventListener('drop', event => {
  if (!event.dataTransfer.types.includes('Files')) return;
  event.preventDefault();
  drop.classList.remove('active');
  addFiles([...event.dataTransfer.files]);
});

// A long transcode can outlive the original challenge. Read its current token
// only when ready to send, and wait for the refreshed widget when necessary.
let challengeError = '', waiting = null;
window.verified = token => {
  challengeError = '';
  waiting?.(token);
  if (['widgetError', 'verification_failed', 'verification_required'].includes(byId('notice').dataset.text)) notify('');
};
window.expired = () => { challengeError = 'verification_failed'; };
window.failed = () => {
  challengeError = 'widgetError';
  waiting?.('');
};
function resetChallenge() {
  challengeError = '';
  try { window.turnstile?.reset(); } catch { challengeError = 'widgetError'; }
}
function verification(signal) {
  if (!window.turnstile) throw new Error('widgetError');
  const token = send.querySelector('[name=cf-turnstile-response]')?.value;
  if (!challengeError && token) return token;
  phase('verifying');
  return new Promise((resolve, reject) => {
    const abort = () => waiting?.('');
    const timer = setTimeout(abort, 120000);
    signal.addEventListener('abort', abort, { once: true });
    waiting = value => {
      clearTimeout(timer);
      signal.removeEventListener('abort', abort);
      waiting = null;
      if (value) resolve(value);
      else reject(new Error(challengeError || 'verification_failed'));
    };
    if (challengeError) resetChallenge();
  });
}

function phase(key, index, percent, filePercent) {
  const meter = byId('meter');
  active.phase = key;
  active.index = index;
  byId('progress').hidden = false;
  cancel.hidden = key === 'sending';
  const compressing = key === 'compress' || key === 'recompress';
  const sequence = compressing ? files.filter(f => f.compress) : files;
  const detail = percent == null ? '' :
    (sequence.indexOf(files[index]) + 1) + ' / ' + sequence.length + ' · ' + percent + '%';
  label(byId('phase'), key, detail);
  label(cancel, key === 'verifying' ? 'cancelVerify' : compressing ? 'cancelCompress' : 'cancel');
  if (percent == null) meter.removeAttribute('value');
  else meter.value = percent;
  if (key === 'starting' || key === 'verifying') rowStates();
  if (index != null) {
    if (key === 'preparing' || percent === 0) rowStates();
    const status = byId('files').children[index].querySelector('.status');
    label(status, percent == null ? 'preparing' : 'percent', Math.min(99, filePercent ?? percent));
  }
}

function idle(failed) {
  byId('fields').disabled = publish.disabled = false;
  byId('progress').hidden = true;
  cancel.hidden = true;
  byId('challenge').hidden = Boolean(batch?.ticket);
  label(publish, !batch?.ticket ? 'submit' : batch.completed === files.length ? 'retrySubmit' : 'retryUpload');
  rowStates(failed);
}

function stop() {
  if (active?.phase === 'sending') return;
  active?.controller.abort();
  active = null;
  batch?.discard();
  batch = null;
  idle();
}
cancel.onclick = () => {
  if (!active || active.phase === 'sending') return;
  stop();
  resetChallenge();
  notify('cancelled');
};
addEventListener('pagehide', stop);

const safeToRetry = ['invalid_fields', 'contact_required', 'invalid_contact', 'invalid_link', 'too_large', 'rate_limited', 'consent_required', 'attachments_incomplete'];
const uploadMessages = new Map([
  ['upload_claimed', 'submission_uncertain'], ['invalid_attachment', 'attachment_type'],
  ['attachment_length', 'attachment_mismatch'], ['attachment_storage', 'attachment_interrupted'],
  ['attachments_incomplete', 'attachment_interrupted'],
]);
send.onsubmit = async event => {
  event.preventDefault();
  if (active || checking) return;
  const report = { publicConsent: send.elements.publicConsent.checked };
  for (const key of ['project', 'type', 'title', 'publicContact', 'description', 'version', 'platform', 'logs', 'attachmentUrl']) {
    report[key] = send.elements[key].value.trim();
  }
  if (files.length && !consent.checked) return notify('privateRequired');
  if (batch?.ticket && batch.expiresAt <= Date.now()) {
    batch.discard();
    idle();
    resetChallenge();
  }
  if (batch && batch.project !== report.project) {
    setFiles(files);
    return notify('privateRequired');
  }
  const controller = new AbortController(), signal = controller.signal;
  active = { controller };
  byId('fields').disabled = publish.disabled = true;
  label(publish, 'working');
  notify('');
  let usedToken = false, item;
  try {
    if (files.length) {
      // Check public fields before spending time on compression or sending any bytes.
      parseSubmission(report, { withAttachments: true });
      batch ??= new Batch(report.project, files);
      await batch.prepare(signal, phase);
      signal.throwIfAborted();
      const token = batch.ticket ? null : await verification(signal);
      signal.throwIfAborted();
      usedToken = Boolean(token);
      await batch.upload(token, signal, phase);
      signal.throwIfAborted();
      rowStates();
    } else {
      report.turnstileToken = await verification(signal);
      signal.throwIfAborted();
      parseSubmission(report);
      usedToken = true;
    }
    // A final POST may have succeeded even if the browser lost the response.
    // Never cancel, delete, or automatically repeat it.
    phase('sending');
    item = await request('/v1/feedback', 'POST', report, batch?.ticket);
    if (!Number.isSafeInteger(item?.number) || item.number < 1 || item.number > 999999999) {
      throw new Error('submission_uncertain');
    }
  } catch (error) {
    if (signal.aborted) return;
    const { phase: stage, index } = active;
    const submitting = stage === 'sending';
    const code = error.message;
    if (['invalid_upload', 'upload_expired', 'upload_claimed'].includes(code) ||
        (submitting && !safeToRetry.includes(code))) {
      batch = null;
    } else if (['attachment_mismatch', 'attachment_type', 'invalid_attachment', 'attachment_length'].includes(code)) {
      batch?.discard();
      batch = null;
    } else if (code === 'attachments_incomplete' && batch) {
      batch.completed = 0;
    }
    const message = uploadMessages.get(code) || (Object.hasOwn(strings, code) ? code :
      submitting ? 'submission_uncertain' : stage === 'preparing' ? 'attachment_unreadable' :
      stage === 'uploading' || stage === 'starting' ? 'attachment_interrupted' : 'unavailable');
    if (message === 'submission_uncertain') send.elements.publicConsent.checked = false;
    if (code === 'invalid_link') send.querySelector('details').open = true;
    active = null;
    idle(index);
    if (usedToken || stage === 'verifying') resetChallenge();
    notify(message);
    return;
  }
  active = batch = null;
  remember(report.project + '/' + item.number);
  send.reset();
  validateContact();
  send.elements.project.value = report.project;
  send.querySelector('details').open = false;
  setFiles([]);
  updateHints();
  updateCounts();
  resetChallenge();
  query.elements.project.value = report.project;
  query.elements.number.value = item.number;
  history.replaceState(null, '', '#status');
  renderTab();
  notify('sent', item.number);
  await showFeedback(report.project, item.number, 1, true);
};

initMarkdown(send, t, label);
translate();
renderTab();
