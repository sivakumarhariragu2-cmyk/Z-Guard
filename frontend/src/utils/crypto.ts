/**
 * Computes a real SHA-256 hex digest of a File using Web Crypto API.
 * Used for client-side duplicate document detection before backend upload.
 */
export async function computeFileSha256(file: File): Promise<string> {
  const buffer = await file.arrayBuffer();
  const hashBuffer = await crypto.subtle.digest('SHA-256', buffer);
  const hashArray = Array.from(new Uint8Array(hashBuffer));
  return hashArray.map((b) => b.toString(16).padStart(2, '0')).join('');
}

const TEXT_EXTENSIONS = new Set(['txt', 'md', 'csv', 'json', 'log', 'xml', 'yaml', 'yml']);
const IMAGE_EXTENSIONS = new Set(['png', 'jpg', 'jpeg', 'webp', 'bmp', 'tiff']);

export function getFileExtension(filename: string): string {
  const idx = filename.lastIndexOf('.');
  return idx >= 0 ? filename.slice(idx + 1).toLowerCase() : '';
}

export function isTextReadableFile(file: File): boolean {
  const ext = getFileExtension(file.name);
  return file.type.startsWith('text/') || TEXT_EXTENSIONS.has(ext);
}

export function isImageFile(file: File): boolean {
  const ext = getFileExtension(file.name);
  return file.type.startsWith('image/') || IMAGE_EXTENSIONS.has(ext);
}

export async function readTextPreview(file: File, maxChars = 12000): Promise<string> {
  const text = await file.text();
  if (text.length <= maxChars) return text;
  return `${text.slice(0, maxChars)}\n\n… [Preview truncated at ${maxChars.toLocaleString()} characters]`;
}
