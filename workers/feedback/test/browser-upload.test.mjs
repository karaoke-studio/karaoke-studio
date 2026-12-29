import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Batch, selectFiles } from '../src/browser-upload.mjs';
import { parseUpload } from '../src/attachment-files.mjs';
import { MiB } from '../src/file-policy.mjs';

const mp4 = '\x00\x00\x00\x18ftypisom';
const zip = 'PK\x03\x04sample00';
function file(name, signature) {
  const bytes = Buffer.from(signature, 'latin1');
  const blob = new Blob([bytes], { type: 'application/octet-stream' });
  return Object.assign(blob, { name, lastModified: 123 });
}
// Larger selections only read the first twelve bytes during validation.
const sized = (name, signature, size) => ({
  name, size, lastModified: 123, slice: (a, b) => file(name, signature).slice(a, b),
});

test('browser inspects signatures, ignores platform MIME guesses and produces a server-valid, anonymous manifest', async () => {
  const items = [
    file('example.PNG', '\x89PNG\r\n\x1a\n1234'), file('name.jpeg', '\xff\xd8\xfftestjpeg0'),
    file('recording.mp4', mp4), file('archive.zip', zip), file('preview.webp', 'RIFF1234WEBP'),
  ];
  const selection = await selectFiles([], items);
  const batch = new Batch('lin-k', selection);
  await batch.prepare(new AbortController().signal, () => {});
  const { files } = parseUpload({
    project: 'lin-k', files: batch.files.map(f => f.manifest), turnstileToken: 'response', attachmentConsent: true,
  });
  assert.deepEqual(files.map(f => f.type), ['image/png', 'image/jpeg', 'video/mp4', 'application/zip', 'image/webp']);
  assert.equal(batch.files[2].blob, items[2]);
  assert(!JSON.stringify(files).includes('recording'));
  await assert.rejects(selectFiles(selection, [file('one.gif', 'GIF89a123456')]), /attachment_count/);
  await assert.rejects(selectFiles([], [items[0], items[0]]), /attachment_duplicate/);
  await assert.rejects(selectFiles([], [file('fake.mp4', zip)]), /attachment_type/);
  await assert.rejects(selectFiles([], [file('fake.zip', 'PK\x03\x04')]), /attachment_type/);
  await assert.rejects(selectFiles([], [file('exe', zip)]), /attachment_type/);
});

test('only MP4s over 50 MiB may exceed the individual limit and require spare space in the total', async () => {
  const image = size => sized('test.gif', 'GIF89a123456', size);
  const large = sized('large.mp4', mp4, 50 * MiB + 1);
  const atLimit = sized('normal.mp4', mp4, 50 * MiB);
  const archive = size => sized('sample.zip', zip, size);
  const files = await selectFiles([], [image(10 * MiB), atLimit, large]);
  assert.deepEqual(files.map(f => f.compress), [false, false, true]);
  await assert.rejects(selectFiles(files, [archive(20 * MiB)]), /attachment_too_large/);
  assert.equal(files.length, 3);
  const full = await selectFiles([], [atLimit, archive(30 * MiB)]);
  assert.equal(full.length, 2);
  await assert.rejects(selectFiles(full, [image(12)]), /attachment_too_large/);
  await assert.rejects(selectFiles([], [archive(50 * MiB + 1)]), /attachment_too_large/);
  await assert.rejects(selectFiles([], [image(10 * MiB + 1)]), /attachment_too_large/);
});
