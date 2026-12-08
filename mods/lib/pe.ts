// Version strings of a Windows PE file (VS_VERSION_INFO → StringFileInfo), read from the raw bytes.
// No PE parser: the strings are UTF-16LE, so each key is searched as UTF-16LE text followed by a 0x0000 terminator.

export interface PeVersionInfo {
  company?: string;
  description?: string;
  product?: string;
  version?: string;
  original?: string;
}

const KEYS: [keyof PeVersionInfo, string][] = [
  ["company", "CompanyName"],
  ["description", "FileDescription"],
  ["product", "ProductName"],
  ["version", "FileVersion"],
  ["original", "OriginalFilename"],
];

function utf16z(text: string): Buffer {
  return Buffer.from(text + "\0", "utf16le");
}

/** The string value after `key` (UTF-16LE, 0x0000 terminated, padded with 0x00 bytes) at or after `from`. */
function valueAfter(buf: Buffer, key: string, from: number): string | undefined {
  const at = buf.indexOf(utf16z(key), from);
  if (at < 0) return undefined;
  let pos = at + utf16z(key).length;
  while (pos < buf.length && buf[pos] === 0) pos++;
  let end = pos;
  while (end + 1 < buf.length && buf.readUInt16LE(end) !== 0) end += 2;
  const text = buf.subarray(pos, end).toString("utf16le").trim();
  return text || undefined;
}

/** Version strings of a PE file. Empty when the file has no VS_VERSION_INFO block. */
export function peVersionInfo(buf: Buffer): PeVersionInfo {
  const block = buf.indexOf(utf16z("VS_VERSION_INFO"));
  if (block < 0) return {};
  const out: PeVersionInfo = {};
  for (const [field, key] of KEYS) {
    const value = valueAfter(buf, key, block);
    if (value !== undefined) out[field] = value;
  }
  return out;
}
