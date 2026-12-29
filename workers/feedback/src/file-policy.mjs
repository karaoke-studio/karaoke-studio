export const MiB = 1024 * 1024;
export const formats = new Map([
  ['image/png', { ext: 'png', magic: /^\x89PNG\r\n\x1a\n/ }],
  ['image/jpeg', { ext: 'jpg', magic: /^\xff\xd8\xff/ }],
  ['image/gif', { ext: 'gif', magic: /^GIF8[79]a/ }],
  ['image/webp', { ext: 'webp', magic: /^RIFF[\s\S]{4}WEBP/ }],
  ['application/zip', { ext: 'zip', magic: /^PK(?:\x03\x04|\x05\x06)/ }],
  ['video/mp4', { ext: 'mp4', magic: /^[\s\S]{4}ftyp(?:iso[0-9m]|mp4[12v]|avc1|M4V |MSNV|dash|hvc1)/ }],
]);

export const maxFiles = 5;
export const maxTotal = 80 * MiB;
export const maxFileSize = type => (type.startsWith('image/') ? 10 : 50) * MiB;
