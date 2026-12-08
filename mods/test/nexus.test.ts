import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";
import { Nexus, downloadFile, fileName, filePageUrl, parseNexusUrl, parseNxm, waitForNxm } from "../lib/nexus.ts";

const KEY = "SECRET-KEY-123";

function fresh(t: TestContext): string {
  const dir = mkdtempSync("/tmp/pi-mods-test-");
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

type Canned = { status?: number; body?: unknown; headers?: Record<string, string> };

// Fake fetch: records every call and answers with the canned responses in order (last one repeats).
function fakeFetch(...replies: Canned[]) {
  const calls: { url: string; init: RequestInit }[] = [];
  const impl = async (input: any, init: RequestInit = {}) => {
    calls.push({ url: String(input), init });
    const r = replies[Math.min(calls.length - 1, replies.length - 1)];
    return new Response(JSON.stringify(r.body ?? {}), { status: r.status ?? 200, headers: r.headers });
  };
  return { calls, impl: impl as unknown as typeof fetch };
}

test("v1 calls send apikey and Application-Name headers", async () => {
  const f = fakeFetch({ body: { name: "alice", is_premium: true } });
  const v = await new Nexus(KEY, f.impl).validate();
  assert.deepEqual(v, { name: "alice", isPremium: true });
  assert.equal(f.calls.length, 1);
  assert.equal(f.calls[0].url, "https://api.nexusmods.com/v1/users/validate.json");
  const h = f.calls[0].init.headers as Record<string, string>;
  assert.equal(h.apikey, KEY);
  assert.equal(h["Application-Name"], "pi-mods");
  assert.equal(h["Application-Version"], "0.1.0");
});

test("validate maps a free account", async () => {
  const f = fakeFetch({ body: { name: "bob", is_premium: false } });
  assert.deepEqual(await new Nexus(KEY, f.impl).validate(), { name: "bob", isPremium: false });
});

test("mod maps v1 fields (ISO updated_time)", async () => {
  const f = fakeFetch({
    body: {
      mod_id: 107,
      name: "Cyber Engine Tweaks",
      version: "1.38.1",
      summary: "s",
      author: "Yamashi",
      updated_time: "2026-11-01T10:00:00Z",
      available: true,
    },
  });
  const m = await new Nexus(KEY, f.impl).mod("cyberpunk2077", 107);
  assert.deepEqual(m, {
    modId: 107,
    name: "Cyber Engine Tweaks",
    version: "1.38.1",
    summary: "s",
    author: "Yamashi",
    updatedAt: "2026-11-01T10:00:00Z",
    available: true,
  });
  assert.equal(f.calls[0].url, "https://api.nexusmods.com/v1/games/cyberpunk2077/mods/107.json");
});

test("mod converts updated_timestamp (epoch seconds)", async () => {
  const f = fakeFetch({ body: { mod_id: 1, name: "x", updated_timestamp: 1796700000 } });
  const m = await new Nexus(KEY, f.impl).mod("cyberpunk2077", 1);
  assert.equal(m.updatedAt, new Date(1796700000 * 1000).toISOString());
});

test("files maps files and file_updates", async () => {
  const f = fakeFetch({
    body: {
      files: [
        {
          file_id: 12345,
          name: "Main",
          version: "1.2",
          category_name: "MAIN",
          file_name: "mod-1.2.zip",
          size_kb: 512,
          uploaded_time: "2026-10-01T00:00:00Z",
          description: "d",
        },
      ],
      file_updates: [{ old_file_id: 1, new_file_id: 12345 }],
    },
  });
  const r = await new Nexus(KEY, f.impl).files("cyberpunk2077", 107);
  assert.deepEqual(r.files, [
    {
      fileId: 12345,
      name: "Main",
      version: "1.2",
      category: "MAIN",
      fileName: "mod-1.2.zip",
      sizeKb: 512,
      uploadedAt: "2026-10-01T00:00:00Z",
      description: "d",
    },
  ]);
  assert.deepEqual(r.updates, [{ oldFileId: 1, newFileId: 12345 }]);
  assert.equal(f.calls[0].url, "https://api.nexusmods.com/v1/games/cyberpunk2077/mods/107/files.json");
});

test("downloadLinks with an nxm pair puts key and expires in the query", async () => {
  const f = fakeFetch({ body: [{ name: "EU", short_name: "EU", URI: "https://cdn.example/file.zip?x=1" }] });
  const links = await new Nexus(undefined, f.impl).downloadLinks("cyberpunk2077", 107, 12345, {
    key: "abc",
    expires: 1796700000,
  });
  assert.deepEqual(links, [{ name: "EU", url: "https://cdn.example/file.zip?x=1" }]);
  const u = new URL(f.calls[0].url);
  assert.equal(u.pathname, "/v1/games/cyberpunk2077/mods/107/files/12345/download_link.json");
  assert.equal(u.searchParams.get("key"), "abc");
  assert.equal(u.searchParams.get("expires"), "1796700000");
});

test("downloadLinks without a pair has no query string", async () => {
  const f = fakeFetch({ body: [{ name: "EU", URI: "https://cdn.example/a" }] });
  await new Nexus(KEY, f.impl).downloadLinks("cyberpunk2077", 107, 12345);
  assert.equal(f.calls[0].url, "https://api.nexusmods.com/v1/games/cyberpunk2077/mods/107/files/12345/download_link.json");
});

test("search builds the GraphQL body and maps nodes; no key is sent", async () => {
  const f = fakeFetch({
    body: {
      data: {
        mods: {
          nodes: [
            {
              modId: 35952,
              name: "Cyber Engine Tweaks",
              version: "1.38.1",
              author: "Yamashi",
              updatedAt: "2026-11-01T10:00:00Z",
              downloads: 999,
              game: { domainName: "cyberpunk2077" },
            },
          ],
        },
      },
    },
  });
  const hits = await new Nexus(KEY, f.impl).search("cyberpunk2077", "Cyber Engine Tweaks", 5);
  assert.deepEqual(hits, [
    {
      modId: 35952,
      name: "Cyber Engine Tweaks",
      version: "1.38.1",
      author: "Yamashi",
      updatedAt: "2026-11-01T10:00:00Z",
      downloads: 999,
    },
  ]);
  assert.equal(f.calls[0].url, "https://api.nexusmods.com/v2/graphql");
  assert.equal(f.calls[0].init.method, "POST");
  const h = f.calls[0].init.headers as Record<string, string>;
  assert.equal(h.apikey, undefined);
  assert.equal(h["Application-Name"], "pi-mods");
  const body = JSON.parse(f.calls[0].init.body as string);
  assert.match(body.query, /mods\(filter:\$f, count:\$c, sort:\[\{downloads:\{direction:DESC\}\}\]\)/);
  assert.deepEqual(body.variables, {
    f: {
      gameDomainName: [{ value: "cyberpunk2077", op: "EQUALS" }],
      nameStemmed: [{ value: "Cyber Engine Tweaks", op: "MATCHES" }],
    },
    c: 5,
  });
});

test("search defaults to 10 results and returns [] for no nodes", async () => {
  const f = fakeFetch({ body: { data: { mods: { nodes: [] } } } });
  assert.deepEqual(await new Nexus(undefined, f.impl).search("cyberpunk2077", "zzz"), []);
  assert.equal(JSON.parse(f.calls[0].init.body as string).variables.c, 10);
});

test("GraphQL errors become a thrown message", async () => {
  const f = fakeFetch({ status: 200, body: { errors: [{ message: "bad filter" }] } });
  await assert.rejects(new Nexus(undefined, f.impl).search("cyberpunk2077", "x"), /bad filter/);
});

test("401 says the key is missing or invalid", async () => {
  const f = fakeFetch({ status: 401, body: { message: "Please provide a valid API Key" } });
  await assert.rejects(new Nexus(KEY, f.impl).validate(), /key missing or invalid \(put it in ~\/\.pi\/secrets\/nexus-api-key\)/);
});

test("403 on download_link says free account needs an nxm link", async () => {
  const f = fakeFetch({ status: 403, body: {} });
  await assert.rejects(
    new Nexus(KEY, f.impl).downloadLinks("cyberpunk2077", 107, 12345),
    /free account: needs an nxm link \(key \+ expires\)/,
  );
});

test("410 says the nxm link expired", async () => {
  const f = fakeFetch({ status: 410, body: {} });
  await assert.rejects(
    new Nexus(undefined, f.impl).downloadLinks("cyberpunk2077", 107, 12345, { key: KEY, expires: 1 }),
    /nxm link expired/,
  );
});

test("429 names the reset time", async () => {
  const f = fakeFetch({
    status: 429,
    body: {},
    headers: { "x-rl-hourly-remaining": "0", "x-rl-hourly-reset": "2026-12-08T14:00:00+00:00" },
  });
  await assert.rejects(new Nexus(KEY, f.impl).mod("cyberpunk2077", 1), /rate limit reached; resets 2026-12-08T14:00:00\+00:00/);
});

test("rate headers are kept in .rate", async () => {
  const f = fakeFetch({
    body: { name: "a", is_premium: false },
    headers: {
      "x-rl-hourly-remaining": "42",
      "x-rl-hourly-reset": "2026-12-08T14:00:00+00:00",
      "x-rl-daily-remaining": "900",
      "x-rl-daily-reset": "2026-12-09T00:00:00+00:00",
    },
  });
  const n = new Nexus(KEY, f.impl);
  await n.validate();
  assert.deepEqual(n.rate, {
    hourlyRemaining: 42,
    hourlyReset: "2026-12-08T14:00:00+00:00",
    dailyRemaining: 900,
    dailyReset: "2026-12-09T00:00:00+00:00",
  });
});

test("hourly remaining below 5 refuses before the next call", async () => {
  const f = fakeFetch({ body: { name: "a", is_premium: false }, headers: { "x-rl-hourly-remaining": "4" } });
  const n = new Nexus(KEY, f.impl);
  await n.validate();
  assert.equal(f.calls.length, 1);
  await assert.rejects(n.validate(), /hourly limit almost used up \(4 left\)/);
  assert.equal(f.calls.length, 1, "no request was sent");
});

test("the key never appears in a thrown message", async () => {
  const leaky = (async () => {
    throw new Error(`connect failed for https://api.nexusmods.com/v1/x?apikey=${KEY}&key=${KEY}`);
  }) as unknown as typeof fetch;
  await assert.rejects(new Nexus(KEY, leaky).validate(), (e: Error) => {
    assert.doesNotMatch(e.message, /SECRET-KEY-123/);
    assert.match(e.message, /\*\*\*/);
    return true;
  });
  for (const status of [400, 401, 403, 404, 410, 429, 500]) {
    const f = fakeFetch({ status, body: {} });
    await assert.rejects(new Nexus(KEY, f.impl).downloadLinks("g", 1, 2, { key: KEY, expires: 1 }), (e: Error) => {
      assert.doesNotMatch(e.message, /SECRET-KEY-123/);
      return true;
    });
  }
});

test("parseNxm accepts a valid link and lowercases the game", () => {
  assert.deepEqual(parseNxm("nxm://Cyberpunk2077/mods/107/files/12345?key=abc&expires=1796700000&user_id=42"), {
    game: "cyberpunk2077",
    modId: 107,
    fileId: 12345,
    key: "abc",
    expires: 1796700000,
    userId: 42,
  });
});

test("parseNxm without user_id omits userId", () => {
  const p = parseNxm("nxm://cyberpunk2077/mods/107/files/12345?key=abc&expires=1796700000");
  assert.equal("userId" in p, false);
});

test("parseNxm rejects bad input", () => {
  const bad = [
    "https://www.nexusmods.com/cyberpunk2077/mods/107",
    "nxm://cyberpunk2077/mods/107/files/12345",
    "nxm://cyberpunk2077/mods/107/files/12345?key=abc",
    "nxm://cyberpunk2077/mods/107/files/12345?key=abc&expires=soon",
    "nxm://cyberpunk2077/mods/107/files/12345?expires=1796700000",
    "nxm://cyberpunk2077/mods/x/files/12345?key=abc&expires=1",
    "",
  ];
  for (const b of bad) assert.throws(() => parseNxm(b), /nxm|link/, b);
});

test("parseNxm error messages do not echo the key", () => {
  assert.throws(() => parseNxm("nxm://g/mods/1/files/2?key=SECRET-KEY-123&expires=x"), (e: Error) => {
    assert.doesNotMatch(e.message, /SECRET-KEY-123/);
    return true;
  });
});

test("parseNexusUrl handles plain and file-specific URLs", () => {
  assert.deepEqual(parseNexusUrl("https://www.nexusmods.com/cyberpunk2077/mods/107"), {
    game: "cyberpunk2077",
    modId: 107,
  });
  assert.deepEqual(parseNexusUrl("https://www.nexusmods.com/cyberpunk2077/mods/107?tab=files&file_id=12345"), {
    game: "cyberpunk2077",
    modId: 107,
    fileId: 12345,
  });
  assert.deepEqual(parseNexusUrl("https://nexusmods.com/Cyberpunk2077/mods/107/"), { game: "cyberpunk2077", modId: 107 });
});

test("parseNexusUrl rejects other hosts, schemes and bad ids", () => {
  const bad = [
    "http://www.nexusmods.com/cyberpunk2077/mods/107",
    "https://example.com/cyberpunk2077/mods/107",
    "https://www.nexusmods.com/cyberpunk2077/mods/abc",
    "https://www.nexusmods.com/cyberpunk2077/mods/107?file_id=x",
    "https://www.nexusmods.com/cyberpunk2077",
    "not a url",
  ];
  for (const b of bad) assert.throws(() => parseNexusUrl(b), /nexusmods\.com|file_id/, b);
});

test("filePageUrl builds the website URL", () => {
  assert.equal(filePageUrl("cyberpunk2077", 107), "https://www.nexusmods.com/cyberpunk2077/mods/107?tab=files&nmm=1");
  assert.equal(
    filePageUrl("cyberpunk2077", 107, 12345),
    "https://www.nexusmods.com/cyberpunk2077/mods/107?tab=files&file_id=12345&nmm=1",
  );
});

test("fileName takes the last segment, decodes it and sanitizes it", () => {
  assert.equal(fileName("https://cdn.example/a/b/mod%20one-1.2.zip?sig=1", "f.zip"), "mod one-1.2.zip");
  const traversal = fileName("https://cdn.example/x/..%2F..%2Fetc%2Fpasswd", "f.zip");
  assert.doesNotMatch(traversal, /[\/\\]/);
  assert.doesNotMatch(traversal, /^\./);
  assert.equal(fileName("https://cdn.example/.hidden", "fb.zip"), "hidden");
  assert.equal(fileName("https://cdn.example/", "fb.zip"), "fb.zip");
  assert.equal(fileName("https://cdn.example/a:b*c?.zip", "x"), "a_b_c");
  assert.equal(fileName("not a url", "fb:zip"), "fb_zip");
});

const FUTURE = Math.floor(Date.now() / 1000) + 3600;
const linkFor = (game: string, mod: number, file: number, expires = FUTURE) =>
  `nxm://${game}/mods/${mod}/files/${file}?key=k${file}&expires=${expires}`;

test("waitForNxm returns a link written after the wait starts and keeps other lines", async (t) => {
  const dir = fresh(t);
  const q = join(dir, "nxm-queue");
  writeFileSync(q, `${linkFor("cyberpunk2077", 5, 9)}\n`);
  const later = linkFor("cyberpunk2077", 107, 12345);
  setTimeout(() => writeFileSync(q, `${readFileSync(q, "utf8")}${later}\n`), 60);
  const got = await waitForNxm(q, { game: "cyberpunk2077", modId: 107, fileId: 12345 }, { timeoutMs: 3000, pollMs: 10 });
  assert.equal(got, later);
  assert.equal(readFileSync(q, "utf8"), `${linkFor("cyberpunk2077", 5, 9)}\n`);
});

test("waitForNxm without fileId matches any file of the mod", async (t) => {
  const dir = fresh(t);
  const q = join(dir, "nxm-queue");
  const a = linkFor("cyberpunk2077", 107, 1);
  writeFileSync(q, `${a}\n`);
  const got = await waitForNxm(q, { game: "cyberpunk2077", modId: 107 }, { timeoutMs: 1000, pollMs: 10 });
  assert.equal(got, a);
  assert.equal(existsSync(q) ? readFileSync(q, "utf8") : "", "");
});

test("waitForNxm drops expired lines and junk", async (t) => {
  const dir = fresh(t);
  const q = join(dir, "nxm-queue");
  const expired = linkFor("cyberpunk2077", 107, 12345, 1000);
  writeFileSync(q, `${expired}\njunk line\n`);
  await assert.rejects(
    waitForNxm(q, { game: "cyberpunk2077", modId: 107, fileId: 12345 }, { timeoutMs: 80, pollMs: 10 }),
    /timed out/,
  );
  assert.equal(existsSync(q) ? readFileSync(q, "utf8") : "", "");
});

test("waitForNxm times out when nothing matches or no file exists", async (t) => {
  const dir = fresh(t);
  const q = join(dir, "nxm-queue");
  await assert.rejects(
    waitForNxm(q, { game: "cyberpunk2077", modId: 107 }, { timeoutMs: 80, pollMs: 10 }),
    /timed out waiting for the nxm link/,
  );
  writeFileSync(q, `${linkFor("cyberpunk2077", 1, 2)}\n`);
  await assert.rejects(waitForNxm(q, { game: "cyberpunk2077", modId: 107 }, { timeoutMs: 50, pollMs: 10 }), /timed out/);
  assert.equal(readFileSync(q, "utf8"), `${linkFor("cyberpunk2077", 1, 2)}\n`);
});

test("waitForNxm honors an AbortSignal", async (t) => {
  const dir = fresh(t);
  const q = join(dir, "nxm-queue");
  const ac = new AbortController();
  setTimeout(() => ac.abort(), 40);
  const started = Date.now();
  await assert.rejects(
    waitForNxm(q, { game: "cyberpunk2077", modId: 107 }, { timeoutMs: 5000, pollMs: 10, signal: ac.signal }),
    /aborted/,
  );
  assert.ok(Date.now() - started < 2000);
});

function streamBody(chunks: Uint8Array[], failAfter = false): ReadableStream<Uint8Array> {
  return new ReadableStream({
    start(c) {
      for (const ch of chunks) c.enqueue(ch);
      if (failAfter) c.error(new Error("connection reset"));
      else c.close();
    },
  });
}

test("downloadFile streams the body to dest and reports progress", async (t) => {
  const dir = fresh(t);
  const dest = join(dir, "out", "mod.zip");
  const fetchImpl = (async () =>
    new Response(streamBody([new Uint8Array([1, 2, 3]), new Uint8Array([4, 5])]), {
      status: 200,
      headers: { "content-length": "5" },
    })) as unknown as typeof fetch;
  const seen: number[] = [];
  const r = await downloadFile("https://cdn.example/mod.zip", dest, {
    fetchImpl,
    onProgress: (b, total) => seen.push(total ?? -1),
  });
  assert.equal(r.bytes, 5);
  assert.deepEqual([...readFileSync(dest)], [1, 2, 3, 4, 5]);
  assert.equal(existsSync(`${dest}.part`), false);
  assert.deepEqual(seen, [5, 5]);
});

test("downloadFile removes .part when the stream fails", async (t) => {
  const dir = fresh(t);
  const dest = join(dir, "mod.zip");
  const fetchImpl = (async () =>
    new Response(streamBody([new Uint8Array([1, 2])], true), { status: 200 })) as unknown as typeof fetch;
  await assert.rejects(downloadFile("https://cdn.example/mod.zip", dest, { fetchImpl }), /connection reset/);
  assert.equal(existsSync(`${dest}.part`), false);
  assert.equal(existsSync(dest), false);
});

test("downloadFile rejects a non-OK response and leaves no file", async (t) => {
  const dir = fresh(t);
  const dest = join(dir, "mod.zip");
  const fetchImpl = (async () => new Response("no", { status: 403 })) as unknown as typeof fetch;
  await assert.rejects(downloadFile("https://cdn.example/mod.zip", dest, { fetchImpl }), /HTTP 403/);
  assert.equal(existsSync(dest), false);
  assert.equal(existsSync(`${dest}.part`), false);
});

test("nxm/pi-mods-nxm appends the link to the queue file", (t) => {
  const dir = fresh(t);
  const script = join(import.meta.dirname, "..", "nxm", "pi-mods-nxm");
  const link = linkFor("cyberpunk2077", 107, 12345);
  execFileSync(script, [link], { env: { ...process.env, PI_MODS_HOME: dir }, stdio: "pipe" });
  execFileSync(script, [link], { env: { ...process.env, PI_MODS_HOME: dir }, stdio: "pipe" });
  assert.equal(readFileSync(join(dir, "nxm-queue"), "utf8"), `${link}\n${link}\n`);
});

test("nxm/pi-mods-nxm rejects a non-nxm argument", (t) => {
  const dir = fresh(t);
  const script = join(import.meta.dirname, "..", "nxm", "pi-mods-nxm");
  assert.throws(
    () => execFileSync(script, ["https://www.nexusmods.com/cyberpunk2077/mods/107"], { env: { ...process.env, PI_MODS_HOME: dir }, stdio: "pipe" }),
    (e: any) => e.status !== 0,
  );
  assert.equal(existsSync(join(dir, "nxm-queue")), false);
});

test("install-nxm-handler.sh parses (not run: it writes outside the sandbox)", () => {
  const script = join(import.meta.dirname, "..", "nxm", "install-nxm-handler.sh");
  execFileSync("bash", ["-n", script], { stdio: "pipe" });
});

test("waitForNxm keeps a link the handler appends while the queue is taken", async (t) => {
  const dir = fresh(t);
  const q = join(dir, "nxm-queue");
  const other = linkFor("cyberpunk2077", 999, 1);
  const want = linkFor("cyberpunk2077", 107, 12345);
  writeFileSync(q, `${other}\n`);
  const late = linkFor("cyberpunk2077", 555, 2);
  setTimeout(() => writeFileSync(q, `${want}\n${late}\n`, { flag: "a" }), 30);
  const got = await waitForNxm(q, { game: "cyberpunk2077", modId: 107, fileId: 12345 }, { timeoutMs: 1000, pollMs: 5 });
  assert.equal(got, want);
  const rest = readFileSync(q, "utf8").trim().split("\n").sort();
  assert.deepEqual(rest, [late, other].sort());
});
