// Nexus Mods client (REST v1 with API key, GraphQL v2 without), nxm:// link parsing and the
// queue file the nxm handler writes. Erasable TypeScript only; Node built-ins only.
import { appendFileSync, createWriteStream, mkdirSync, readFileSync, renameSync, rmSync } from "node:fs";
import { dirname } from "node:path";
import { Readable, Transform } from "node:stream";
import { pipeline } from "node:stream/promises";

const V1 = "https://api.nexusmods.com/v1";
const GRAPHQL = "https://api.nexusmods.com/v2/graphql";

const SEARCH_QUERY =
  "query($f: ModsFilter, $c: Int){ mods(filter:$f, count:$c, sort:[{downloads:{direction:DESC}}]){ nodes { modId name version author updatedAt downloads game { domainName } } } }";

export interface NexusMod {
  modId: number;
  name: string;
  version?: string;
  summary?: string;
  author?: string;
  updatedAt?: string;
  available?: boolean;
}

export interface NexusFile {
  fileId: number;
  name: string;
  version?: string;
  category?: string;
  fileName: string;
  sizeKb: number;
  uploadedAt?: string;
  description?: string;
}

export interface NexusSearchHit {
  modId: number;
  name: string;
  version?: string;
  author?: string;
  updatedAt?: string;
  downloads?: number;
}

export interface DownloadLink {
  name: string;
  url: string;
}

export interface RateInfo {
  hourlyRemaining?: number;
  hourlyReset?: string;
  dailyRemaining?: number;
  dailyReset?: string;
}

/** Epoch seconds become ISO text; other values pass through. */
function isoTime(v: unknown): string | undefined {
  if (typeof v === "number") return new Date(v * 1000).toISOString();
  if (typeof v === "string") return v;
  return undefined;
}

function resetText(v: string): string {
  return /^\d+$/.test(v) ? new Date(Number(v) * 1000).toISOString() : v;
}

export class Nexus {
  rate: RateInfo = {};
  private key: string | undefined;
  private fetchImpl: typeof fetch;

  constructor(key: string | undefined, fetchImpl: typeof fetch = fetch) {
    this.key = key;
    this.fetchImpl = fetchImpl;
  }

  async validate(): Promise<{ name: string; isPremium: boolean }> {
    const j = await this.v1("/users/validate.json");
    return { name: j.name, isPremium: !!j.is_premium };
  }

  async mod(game: string, modId: number): Promise<NexusMod> {
    const j = await this.v1(`/games/${encodeURIComponent(game)}/mods/${modId}.json`);
    return {
      modId: j.mod_id,
      name: j.name,
      version: j.version,
      summary: j.summary,
      author: j.author,
      updatedAt: isoTime(j.updated_time ?? j.updated_timestamp),
      available: j.available,
    };
  }

  async files(game: string, modId: number): Promise<{ files: NexusFile[]; updates: { oldFileId: number; newFileId: number }[] }> {
    const j = await this.v1(`/games/${encodeURIComponent(game)}/mods/${modId}/files.json`);
    return {
      files: (j.files ?? []).map((f: any) => ({
        fileId: f.file_id,
        name: f.name,
        version: f.version,
        category: f.category_name,
        fileName: f.file_name,
        sizeKb: f.size_kb,
        uploadedAt: isoTime(f.uploaded_time),
        description: f.description,
      })),
      updates: (j.file_updates ?? []).map((u: any) => ({ oldFileId: u.old_file_id, newFileId: u.new_file_id })),
    };
  }

  /** Free accounts must pass the key and expires from an nxm link; Premium accounts pass neither. */
  async downloadLinks(
    game: string,
    modId: number,
    fileId: number,
    nxm?: { key: string; expires: number },
  ): Promise<DownloadLink[]> {
    const path = `/games/${encodeURIComponent(game)}/mods/${modId}/files/${fileId}/download_link.json`;
    const query = nxm ? new URLSearchParams({ key: nxm.key, expires: String(nxm.expires) }) : undefined;
    const list: any[] = await this.v1(path, query, "download");
    return list.map((l) => ({ name: l.name, url: l.URI }));
  }

  async search(game: string, query: string, count = 10): Promise<NexusSearchHit[]> {
    const data = await this.gql({
      query: SEARCH_QUERY,
      variables: {
        f: {
          gameDomainName: [{ value: game, op: "EQUALS" }],
          // Stemmed full-text match: "EquipmentEx" style queries still need words, e.g. "equipment ex".
          nameStemmed: [{ value: query, op: "MATCHES" }],
        },
        c: count,
      },
    });
    return (data?.mods?.nodes ?? []).map((n: any) => ({
      modId: n.modId,
      name: n.name,
      version: n.version,
      author: n.author,
      updatedAt: n.updatedAt,
      downloads: n.downloads,
    }));
  }

  private headers(withKey: boolean): Record<string, string> {
    const h: Record<string, string> = {
      accept: "application/json",
      "Application-Name": "pi-mods",
      "Application-Version": "0.1.0",
    };
    if (withKey && this.key) h.apikey = this.key;
    return h;
  }

  private redact(msg: string): string {
    return this.key ? msg.split(this.key).join("***") : msg;
  }

  private async send(url: string, init: RequestInit): Promise<Response> {
    try {
      return await this.fetchImpl(url, init);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      throw new Error(`Nexus request failed: ${this.redact(msg)}`);
    }
  }

  private async v1(path: string, query?: URLSearchParams, ctx?: "download"): Promise<any> {
    const left = this.rate.hourlyRemaining;
    if (left !== undefined && left < 5) {
      throw new Error(`Nexus hourly limit almost used up (${left} left); resets ${this.rate.hourlyReset ?? "later"}. Not calling.`);
    }
    const qs = query && query.toString() ? `?${query}` : "";
    const res = await this.send(`${V1}${path}${qs}`, { headers: this.headers(true) });
    this.readRate(res.headers);
    if (!res.ok) throw this.httpError(res.status, ctx);
    return res.json();
  }

  private async gql(body: { query: string; variables: unknown }): Promise<any> {
    const res = await this.send(GRAPHQL, {
      method: "POST",
      headers: { ...this.headers(false), "content-type": "application/json" },
      body: JSON.stringify(body),
    });
    const json: any = await res.json().catch(() => undefined);
    if (json?.errors?.length) throw new Error(`Nexus search failed: ${json.errors[0].message}`);
    if (!res.ok) throw this.httpError(res.status);
    return json?.data;
  }

  private readRate(h: Headers): void {
    const hr = h.get("x-rl-hourly-remaining");
    const dr = h.get("x-rl-daily-remaining");
    const hReset = h.get("x-rl-hourly-reset");
    const dReset = h.get("x-rl-daily-reset");
    if (hr !== null) this.rate.hourlyRemaining = Number(hr);
    if (dr !== null) this.rate.dailyRemaining = Number(dr);
    if (hReset !== null) this.rate.hourlyReset = resetText(hReset);
    if (dReset !== null) this.rate.dailyReset = resetText(dReset);
  }

  private httpError(status: number, ctx?: "download"): Error {
    if (status === 429) {
      const reset = this.rate.dailyRemaining === 0 ? this.rate.dailyReset : this.rate.hourlyReset;
      return new Error(`Nexus rate limit reached; resets ${reset ?? "later"}`);
    }
    if (status === 401) {
      return new Error("Nexus API key missing or invalid (put it in ~/.pi/secrets/nexus-api-key)");
    }
    if (status === 403 && ctx === "download") {
      return new Error("free account: needs an nxm link (key + expires)");
    }
    if (status === 400 && ctx === "download") return new Error("nxm key rejected (invalid key)");
    if (status === 410) return new Error("nxm link expired");
    if (status === 404) return new Error("Nexus: not found (404)");
    return new Error(`Nexus API error ${status}`);
  }
}

const NXM_RE = /^nxm:\/\/([A-Za-z0-9_-]+)\/mods\/(\d+)\/files\/(\d+)\?([^#]*)$/;

/** nxm://<game>/mods/<modId>/files/<fileId>?key=..&expires=..&user_id=.. */
export function parseNxm(link: string): {
  game: string;
  modId: number;
  fileId: number;
  key: string;
  expires: number;
  userId?: number;
} {
  const m = NXM_RE.exec(link.trim());
  if (!m) throw new Error("not an nxm link");
  const q = new URLSearchParams(m[4]);
  const key = q.get("key");
  const expires = q.get("expires") ?? "";
  if (!key || !/^\d+$/.test(expires)) throw new Error("nxm link has no key or expires");
  const out: { game: string; modId: number; fileId: number; key: string; expires: number; userId?: number } = {
    game: m[1].toLowerCase(),
    modId: Number(m[2]),
    fileId: Number(m[3]),
    key,
    expires: Number(expires),
  };
  const uid = q.get("user_id");
  if (uid !== null && /^\d+$/.test(uid)) out.userId = Number(uid);
  return out;
}

/** https://www.nexusmods.com/<game>/mods/<id>[?tab=files&file_id=<fid>] */
export function parseNexusUrl(url: string): { game: string; modId: number; fileId?: number } {
  let u: URL;
  try {
    u = new URL(url.trim());
  } catch {
    throw new Error("not a nexusmods.com mod URL");
  }
  const m = /^\/([A-Za-z0-9_-]+)\/mods\/(\d+)\/?$/.exec(u.pathname);
  if (u.protocol !== "https:" || !/^(www\.)?nexusmods\.com$/.test(u.hostname) || !m) {
    throw new Error("not a nexusmods.com mod URL");
  }
  const fid = u.searchParams.get("file_id");
  if (fid !== null && !/^\d+$/.test(fid)) throw new Error("bad file_id in nexusmods.com URL");
  const out: { game: string; modId: number; fileId?: number } = { game: m[1].toLowerCase(), modId: Number(m[2]) };
  if (fid !== null) out.fileId = Number(fid);
  return out;
}

/** Files tab URL. nmm=1 makes the Download button hand an nxm:// link to the mod manager, not a manual download. */
export function filePageUrl(game: string, modId: number, fileId?: number): string {
  const base = `https://www.nexusmods.com/${game}/mods/${modId}?tab=files`;
  return fileId === undefined ? `${base}&nmm=1` : `${base}&file_id=${fileId}&nmm=1`;
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(new Error("aborted"));
    const onAbort = () => {
      clearTimeout(timer);
      reject(new Error("aborted"));
    };
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/** One pass over the queue: returns the first matching link and keeps the rest (expired and junk lines are dropped).
 * The handler appends at any time, so the queue is never rewritten in place: it is renamed away (atomic), read,
 * and the kept lines are appended back. A link appended meanwhile lands in a new queue file and is kept. */
function takeMatch(
  queueFile: string,
  match: { game: string; modId: number; fileId?: number },
): string | undefined {
  let peek: string;
  try {
    peek = readFileSync(queueFile, "utf8");
  } catch {
    return undefined;
  }
  if (!peek.trim()) return undefined;
  const taken = `${queueFile}.${process.pid}.take`;
  renameSync(queueFile, taken);
  const text = readFileSync(taken, "utf8");
  rmSync(taken, { force: true });
  const now = Date.now();
  const keep: string[] = [];
  let hit: string | undefined;
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    let p: ReturnType<typeof parseNxm>;
    try {
      p = parseNxm(line);
    } catch {
      continue;
    }
    if (p.expires * 1000 < now) continue;
    const same =
      p.game === match.game.toLowerCase() &&
      p.modId === match.modId &&
      (match.fileId === undefined || p.fileId === match.fileId);
    if (!hit && same) {
      hit = line;
      continue;
    }
    keep.push(line);
  }
  if (keep.length) appendFileSync(queueFile, keep.map((l) => `${l}\n`).join(""), { mode: 0o600 });
  return hit;
}

/** Poll the queue file until a matching nxm link appears. Returns the link line and removes it from the queue. */
export async function waitForNxm(
  queueFile: string,
  match: { game: string; modId: number; fileId?: number },
  opts: { timeoutMs: number; signal?: AbortSignal; pollMs?: number },
): Promise<string> {
  const pollMs = opts.pollMs ?? 500;
  const deadline = Date.now() + opts.timeoutMs;
  for (;;) {
    const hit = takeMatch(queueFile, match);
    if (hit) return hit;
    if (Date.now() >= deadline) throw new Error("timed out waiting for the nxm link (click Mod Manager Download on the Nexus page)");
    await sleep(pollMs, opts.signal);
  }
}

/** Streams url to dest through `dest + ".part"`; the .part file is removed on failure. */
export async function downloadFile(
  url: string,
  dest: string,
  opts: {
    signal?: AbortSignal;
    onProgress?: (bytes: number, total?: number) => void;
    fetchImpl?: typeof fetch;
  } = {},
): Promise<{ bytes: number }> {
  const fetchFn = opts.fetchImpl ?? fetch;
  const res = await fetchFn(url, { signal: opts.signal });
  if (!res.ok) throw new Error(`download failed: HTTP ${res.status}`);
  const total = Number(res.headers.get("content-length")) || undefined;
  mkdirSync(dirname(dest), { recursive: true });
  const part = `${dest}.part`;
  let bytes = 0;
  const counter = new Transform({
    transform(chunk, _enc, cb) {
      bytes += chunk.length;
      opts.onProgress?.(bytes, total);
      cb(null, chunk);
    },
  });
  try {
    const src = res.body ? Readable.fromWeb(res.body as any) : Readable.from([]);
    await pipeline(src, counter, createWriteStream(part));
    renameSync(part, dest);
  } catch (e) {
    rmSync(part, { force: true });
    throw e;
  }
  return { bytes };
}

function clean(s: string): string {
  return s
    .replace(/[\x00-\x1f\x7f\\/:*?"<>|]/g, "_")
    .replace(/^\.+/, "")
    .trim();
}

/** Last URL path segment, decoded and sanitized; falls back when that is empty. */
export function fileName(url: string, fallback: string): string {
  let last = "";
  try {
    last = new URL(url).pathname.split("/").pop() ?? "";
  } catch {
    last = "";
  }
  try {
    last = decodeURIComponent(last);
  } catch {
    // keep the raw segment
  }
  return clean(last) || clean(fallback) || "download";
}
