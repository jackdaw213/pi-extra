import { test } from "node:test";
import assert from "node:assert/strict";
import { appendFileSync, chmodSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { dirname, join } from "node:path";
import { execFileSync } from "node:child_process";
import type { TestContext } from "node:test";
import { runAction } from "../lib/actions.ts";
import type { Deps, NexusLike, Params } from "../lib/actions.ts";
import { GAMES, statePaths } from "../lib/config.ts";
import { loadManifest, saveManifest } from "../lib/manifest.ts";
import { resolveGame } from "../lib/steam.ts";
import type { GameInfo, Manifest, StatePaths } from "../lib/types.ts";

interface Env {
  dir: string;
  root: string;
  home: string;
  game: GameInfo;
  paths: StatePaths;
}

function fresh(t: TestContext): string {
  const dir = mkdtempSync("/tmp/pi-mods-test-");
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

/** Fake Cyberpunk install (only the mod dirs) with a home whose config.json points at it. */
function setup(t: TestContext): Env {
  const dir = fresh(t);
  const root = join(dir, "game");
  for (const d of ["archive/pc/mod", "r6/scripts", "bin/x64", "red4ext/plugins"]) mkdirSync(join(root, d), { recursive: true });
  const home = join(dir, "home");
  mkdirSync(home);
  writeFileSync(join(home, "config.json"), JSON.stringify({ gameRoots: { cyberpunk2077: root } }));

  const saved: Record<string, string | undefined> = {
    PI_MODS_HOME: process.env.PI_MODS_HOME,
    PI_MODS_STEAM_ROOT: process.env.PI_MODS_STEAM_ROOT,
    PI_MODS_KEY_FILE: process.env.PI_MODS_KEY_FILE,
  };
  process.env.PI_MODS_HOME = home;
  process.env.PI_MODS_STEAM_ROOT = join(dir, "steam");
  process.env.PI_MODS_KEY_FILE = join(dir, "key");
  t.after(() => {
    for (const [k, v] of Object.entries(saved)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  });
  return { dir, root, home, game: { ...GAMES.cyberpunk2077, root }, paths: statePaths(home) };
}

/** A zip built with the real 7z from the given relative files. */
function makeZip(dir: string, zipName: string, files: Record<string, string>): string {
  const src = mkdtempSync(join(dir, "src-"));
  for (const [rel, body] of Object.entries(files)) {
    mkdirSync(dirname(join(src, rel)), { recursive: true });
    writeFileSync(join(src, rel), body);
  }
  const zip = join(dir, zipName);
  execFileSync("7z", ["a", "-tzip", "-bd", "-bso0", "-bsp0", zip, "."], { cwd: src });
  return zip;
}

const V1 = { "archive/pc/mod/foo.archive": "v1 archive", "r6/scripts/foo.reds": "// v1" };

function fakeNexus(over: Partial<NexusLike> = {}): NexusLike {
  return {
    rate: { hourlyRemaining: 80, hourlyReset: "2024-06-01T01:00:00Z" },
    validate: async () => ({ name: "tester", isPremium: false }),
    mod: async (_game, modId) => ({ modId, name: "Test Mod", version: "1.0" }),
    files: async () => ({ files: [], updates: [] }),
    downloadLinks: async () => [],
    search: async () => [],
    ...over,
  };
}

function depsFor(env: Env, over: Partial<Deps> = {}): Deps {
  return {
    nexus: fakeNexus(),
    hasKey: true,
    paths: env.paths,
    resolveGame,
    confirm: () => undefined,
    openUrl: async () => {},
    progress: () => {},
    now: () => Date.parse("2024-06-01T00:00:00Z"),
    ...over,
  };
}

/** A confirm dialog that records what it was asked and answers `answer`. */
function dialog(answer: boolean, asked: string[] = []): Deps["confirm"] {
  return (title, msg) => {
    asked.push(`${title}\n${msg}`);
    return Promise.resolve(answer);
  };
}

function planIdOf(text: string): string {
  const m = /plan_id: (p-\S+)/.exec(text);
  assert.ok(m, `no plan_id in: ${text}`);
  return m[1];
}

function stagedJson(env: Env, slugName: string): any {
  return JSON.parse(readFileSync(join(env.paths.staging("cyberpunk2077"), `${slugName}.json`), "utf8"));
}

test("archive_path download, plan, install (confirmed), list and undo", async (t) => {
  const env = setup(t);
  const zip = makeZip(env.dir, "Foo-1.zip", V1);
  const d = depsFor(env);
  const down = await runAction({ action: "download", game: "cyberpunk2077", archive_path: zip, name: "Foo Mod" }, d);
  assert.match(down, /Archive: Foo-1\.zip/);
  assert.match(down, /FOMOD: no/);
  assert.match(down, /archive\/pc\/mod\/foo\.archive/);
  assert.match(down, /Next: mods plan archive=Foo-1\.zip/);
  assert.equal(stagedJson(env, "foo-1").name, "Foo Mod");

  const planned = await runAction({ action: "plan", game: "cyberpunk2077", archive: "Foo-1.zip" }, d);
  assert.match(planned, /Install: Foo Mod/);
  assert.match(planned, /add 2/);
  const planId = planIdOf(planned);

  const asked: string[] = [];
  const text = await runAction({ action: "install", plan_id: planId }, depsFor(env, { confirm: dialog(true, asked) }));
  assert.match(text, /^Installed Foo Mod \(foo-mod\): 2 files/);
  assert.equal(asked.length, 1);
  assert.match(asked[0], /^Install Foo Mod\?/);
  assert.match(asked[0], /Files: add 2/);
  assert.equal(readFileSync(join(env.root, "archive/pc/mod/foo.archive"), "utf8"), "v1 archive");
  assert.ok(existsSync(join(env.root, "r6/scripts/foo.reds")));

  const listed = await runAction({ action: "list" }, depsFor(env));
  assert.match(listed, /\| cyberpunk2077 \| foo-mod \| Foo Mod \|/);

  const undoAsked: string[] = [];
  const undone = await runAction({ action: "undo", game: "cyberpunk2077", id: "foo-mod" }, depsFor(env, { confirm: dialog(true, undoAsked) }));
  assert.match(undone, /^Undone Foo Mod: removed 2 files, restored 0/);
  assert.match(undoAsked[0], /Remove 2 files, restore 0 backups/);
  assert.equal(existsSync(join(env.root, "archive/pc/mod/foo.archive")), false);
  assert.equal(loadManifest("cyberpunk2077", "foo-mod", env.paths), undefined);
});

test("install refused by the operator changes nothing", async (t) => {
  const env = setup(t);
  const zip = makeZip(env.dir, "Foo-1.zip", V1);
  const text = await runAction({ action: "download", archive_path: zip, game: "cyberpunk2077" }, depsFor(env));
  assert.match(text, /plan_id|Next/);
  const planId = planIdOf(await runAction({ action: "plan", archive: "Foo-1.zip", game: "cyberpunk2077" }, depsFor(env)));

  const answer = await runAction({ action: "install", plan_id: planId }, depsFor(env, { confirm: dialog(false) }));
  assert.equal(answer, "Cancelled by the operator.");
  assert.equal(existsSync(join(env.root, "archive/pc/mod/foo.archive")), false);
  assert.equal(loadManifest("cyberpunk2077", "foo-1", env.paths), undefined);
});

test("install without a UI is an error and changes nothing", async (t) => {
  const env = setup(t);
  const zip = makeZip(env.dir, "Foo-1.zip", V1);
  await runAction({ action: "download", archive_path: zip, game: "cyberpunk2077" }, depsFor(env));
  const planId = planIdOf(await runAction({ action: "plan", archive: "Foo-1.zip", game: "cyberpunk2077" }, depsFor(env)));
  await assert.rejects(
    runAction({ action: "install", plan_id: planId }, depsFor(env, { confirm: () => undefined })),
    /install needs the interactive UI/,
  );
  assert.equal(existsSync(join(env.root, "archive/pc/mod/foo.archive")), false);
});

test("download from a Nexus link: nxm link from the queue, archive fetched and staged", async (t) => {
  const env = setup(t);
  const zipBytes = readFileSync(makeZip(env.dir, "TestMod-1.0.zip", V1));
  const server = createServer((_req, res) => {
    res.writeHead(200, { "content-type": "application/zip" });
    res.end(zipBytes);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  const { port } = server.address() as AddressInfo;

  const opened: string[] = [];
  const links: { modId: number; fileId: number; nxm?: { key: string; expires: number } }[] = [];
  const progress: string[] = [];
  const expires = Math.floor(Date.now() / 1000) + 3600;
  const timer = setTimeout(() => {
    appendFileSync(env.paths.queue, `nxm://cyberpunk2077/mods/42/files/7?key=abc&expires=${expires}&user_id=1\n`);
  }, 100);
  t.after(() => clearTimeout(timer));

  const nexus = fakeNexus({
    validate: async () => ({ name: "tester", isPremium: false }),
    files: async () => ({
      files: [
        { fileId: 6, name: "Old", version: "0.9", category: "OLD_VERSION", fileName: "old.zip", sizeKb: 1, uploadedAt: "2023-01-01T00:00:00Z" },
        { fileId: 7, name: "Main", version: "1.0", category: "MAIN", fileName: "TestMod-1.0.zip", sizeKb: 1, uploadedAt: "2024-01-01T00:00:00Z" },
      ],
      updates: [],
    }),
    downloadLinks: async (_game, modId, fileId, nxm) => {
      links.push({ modId, fileId, nxm });
      return [{ name: "TestMod-1.0.zip", url: `http://127.0.0.1:${port}/file` }];
    },
  });
  const text = await runAction(
    { action: "download", game: "cyberpunk2077", url: "https://www.nexusmods.com/cyberpunk2077/mods/42", timeout_s: 10 },
    depsFor(env, { nexus, openUrl: async (u) => void opened.push(u), progress: (p) => void progress.push(p) }),
  );

  assert.match(text, /Archive: TestMod-1\.0\.zip/);
  assert.match(text, /Next: mods plan archive=TestMod-1\.0\.zip/);
  assert.deepEqual(opened, ["https://www.nexusmods.com/cyberpunk2077/mods/42?tab=files&file_id=7&nmm=1"]);
  assert.ok(progress.some((p) => p.includes("Waiting for the nxm link")));
  assert.deepEqual(links, [{ modId: 42, fileId: 7, nxm: { key: "abc", expires } }]);
  assert.ok(existsSync(join(env.paths.archives("cyberpunk2077"), "TestMod-1.0.zip")));
  assert.ok(existsSync(join(env.paths.staging("cyberpunk2077"), "testmod-1-0", "archive/pc/mod/foo.archive")));
  assert.equal(stagedJson(env, "testmod-1-0").nexus.modId, 42);
  assert.equal(existsSync(env.paths.queue), false); // the used link was taken out of the queue
});

/** Local server: GET /<modId> serves that mod's archive. */
async function serveArchives(t: TestContext, archives: Record<string, Buffer>): Promise<number> {
  const server = createServer((req, res) => {
    res.writeHead(200, { "content-type": "application/zip" });
    res.end(archives[req.url ?? ""]);
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  return (server.address() as AddressInfo).port;
}

/** One MAIN file per mod; file id = mod id x 10. */
function mainFile(modId: number) {
  return { fileId: modId * 10, name: "Main", version: "1.0", category: "MAIN", fileName: `Mod${modId}.zip`, sizeKb: 1, uploadedAt: "2024-01-01T00:00:00Z" };
}

/** Appends the nxm lines once `pages` Nexus pages are open. Returns how many were open at that moment. */
async function feedWhenOpen(queue: string, opened: string[], pages: number, lines: string[]): Promise<number> {
  for (let i = 0; i < 400 && opened.length < pages; i++) await new Promise((r) => setTimeout(r, 5));
  const seen = opened.length;
  appendFileSync(queue, lines.map((l) => `${l}\n`).join(""));
  return seen;
}

test("batch of two free-account mods: both pages open before a link lands; reverse-order links both match; both staged", async (t) => {
  const env = setup(t);
  const port = await serveArchives(t, {
    "/42": readFileSync(makeZip(env.dir, "Mod42.zip", { "archive/pc/mod/m42.archive": "42" })),
    "/43": readFileSync(makeZip(env.dir, "Mod43.zip", { "archive/pc/mod/m43.archive": "43" })),
  });
  const expires = Math.floor(Date.now() / 1000) + 3600;
  const opened: string[] = [];
  const fed = feedWhenOpen(env.paths.queue, opened, 2, [
    `nxm://cyberpunk2077/mods/43/files/430?key=k43&expires=${expires}`,
    `nxm://cyberpunk2077/mods/42/files/420?key=k42&expires=${expires}`,
  ]);
  const links: { modId: number; fileId?: number; nxm?: { key: string; expires: number } }[] = [];
  const progress: string[] = [];
  const nexus = fakeNexus({
    mod: async (_game, modId) => ({ modId, name: `Mod ${modId}`, version: "1.0" }),
    files: async (_game, modId) => ({ files: [mainFile(modId)], updates: [] }),
    downloadLinks: async (_game, modId, fileId, nxm) => {
      links.push({ modId, fileId, nxm });
      return [{ name: "archive", url: `http://127.0.0.1:${port}/${modId}` }];
    },
  });
  const text = await runAction(
    { action: "download", game: "cyberpunk2077", items: [{ mod_id: 42 }, { mod_id: 43 }], timeout_s: 10 },
    depsFor(env, { nexus, openUrl: async (u) => void opened.push(u), progress: (p) => void progress.push(p) }),
  );

  assert.equal(await fed, 2, "both pages were open before the first link landed");
  assert.deepEqual(opened, [
    "https://www.nexusmods.com/cyberpunk2077/mods/42?tab=files&file_id=420&nmm=1",
    "https://www.nexusmods.com/cyberpunk2077/mods/43?tab=files&file_id=430&nmm=1",
  ]);
  assert.ok(progress.some((p) => p.includes("Waiting for 2 nxm links")));
  assert.deepEqual(links, [
    { modId: 42, fileId: 420, nxm: { key: "k42", expires } },
    { modId: 43, fileId: 430, nxm: { key: "k43", expires } },
  ]);
  assert.equal(text.match(/^Archive: /gm)?.length, 2);
  assert.match(text, /^Archive: Mod42\.zip$/m);
  assert.match(text, /^Archive: Mod43\.zip$/m);
  for (const n of ["42", "43"]) {
    assert.ok(existsSync(join(env.paths.archives("cyberpunk2077"), `Mod${n}.zip`)));
    assert.ok(existsSync(join(env.paths.staging("cyberpunk2077"), `mod${n}`, `archive/pc/mod/m${n}.archive`)));
  }
  assert.equal(existsSync(env.paths.queue), false); // both links were taken out of the queue
});

test("batch with a premium account: no page opens, each archive comes straight from the API", async (t) => {
  const env = setup(t);
  const port = await serveArchives(t, {
    "/42": readFileSync(makeZip(env.dir, "Mod42.zip", { "archive/pc/mod/m42.archive": "42" })),
    "/43": readFileSync(makeZip(env.dir, "Mod43.zip", { "archive/pc/mod/m43.archive": "43" })),
  });
  const opened: string[] = [];
  const nxms: unknown[] = [];
  const nexus = fakeNexus({
    validate: async () => ({ name: "tester", isPremium: true }),
    mod: async (_game, modId) => ({ modId, name: `Mod ${modId}`, version: "1.0" }),
    files: async (_game, modId) => ({ files: [mainFile(modId)], updates: [] }),
    downloadLinks: async (_game, modId, _fileId, nxm) => {
      nxms.push(nxm);
      return [{ name: "archive", url: `http://127.0.0.1:${port}/${modId}` }];
    },
  });
  const text = await runAction(
    { action: "download", game: "cyberpunk2077", items: [{ mod_id: 42 }, { mod_id: 43 }] },
    depsFor(env, { nexus, openUrl: async (u) => void opened.push(u) }),
  );
  assert.deepEqual(opened, []);
  assert.deepEqual(nxms, [undefined, undefined]);
  assert.equal(text.match(/^Archive: /gm)?.length, 2);
  assert.ok(existsSync(join(env.paths.archives("cyberpunk2077"), "Mod43.zip")));
});

test("batch: a mod whose files lookup fails is reported as Failed; the other mod still downloads", async (t) => {
  const env = setup(t);
  const port = await serveArchives(t, { "/42": readFileSync(makeZip(env.dir, "Mod42.zip", { "archive/pc/mod/m42.archive": "42" })) });
  const expires = Math.floor(Date.now() / 1000) + 3600;
  const opened: string[] = [];
  const fed = feedWhenOpen(env.paths.queue, opened, 1, [`nxm://cyberpunk2077/mods/42/files/420?key=k42&expires=${expires}`]);
  const nexus = fakeNexus({
    mod: async (_game, modId) => ({ modId, name: `Mod ${modId}`, version: "1.0" }),
    files: async (_game, modId) => {
      if (modId === 43) throw new Error("Nexus API error 500");
      return { files: [mainFile(modId)], updates: [] };
    },
    downloadLinks: async (_game, modId) => [{ name: "archive", url: `http://127.0.0.1:${port}/${modId}` }],
  });
  const text = await runAction(
    { action: "download", game: "cyberpunk2077", items: [{ mod_id: 42 }, { mod_id: 43 }], timeout_s: 10 },
    depsFor(env, { nexus, openUrl: async (u) => void opened.push(u) }),
  );
  assert.equal(await fed, 1);
  assert.match(text, /^Failed mod 43: Nexus API error 500$/m);
  assert.match(text, /^Archive: Mod42\.zip$/m);
  assert.deepEqual(opened, ["https://www.nexusmods.com/cyberpunk2077/mods/42?tab=files&file_id=420&nmm=1"], "the failed mod opens no page");
  assert.ok(existsSync(join(env.paths.archives("cyberpunk2077"), "Mod42.zip")));
});

test("batch where every mod fails returns one Failed line each instead of throwing", async (t) => {
  const env = setup(t);
  const nexus = fakeNexus({
    files: async () => {
      throw new Error("Nexus API error 500");
    },
  });
  const text = await runAction(
    { action: "download", game: "cyberpunk2077", items: [{ mod_id: 42 }, { url: "https://www.nexusmods.com/cyberpunk2077/mods/43" }] },
    depsFor(env, { nexus }),
  );
  assert.match(text, /^Failed mod 42: Nexus API error 500$/m);
  assert.match(text, /^Failed https:\/\/www\.nexusmods\.com\/cyberpunk2077\/mods\/43: Nexus API error 500$/m);
});

test("download: items with url, mod_id or archive_path is an error; items without an API key is an error", async (t) => {
  const env = setup(t);
  const items = [{ mod_id: 43 }];
  await assert.rejects(
    runAction({ action: "download", game: "cyberpunk2077", url: "https://www.nexusmods.com/cyberpunk2077/mods/42", items }, depsFor(env)),
    /pass items or url\/mod_id, not both/,
  );
  await assert.rejects(runAction({ action: "download", game: "cyberpunk2077", mod_id: 42, items }, depsFor(env)), /pass items or url\/mod_id, not both/);
  await assert.rejects(
    runAction({ action: "download", game: "cyberpunk2077", archive_path: "/x.zip", items }, depsFor(env)),
    /pass items or url\/mod_id, not both/,
  );
  await assert.rejects(runAction({ action: "download", game: "cyberpunk2077", items }, depsFor(env, { hasKey: false })), /\/mods key/);
});

test("download without an API key asks the operator to run /mods key", async (t) => {
  const env = setup(t);
  await assert.rejects(
    runAction({ action: "download", game: "cyberpunk2077", mod_id: 42 }, depsFor(env, { hasKey: false })),
    /\/mods key/,
  );
});

test("plan detects replaces from the Nexus mod id and the update installs over the old version", async (t) => {
  const env = setup(t);
  const d = depsFor(env);
  const v1 = makeZip(env.dir, "Foo-1.zip", V1);
  const v2 = makeZip(env.dir, "Foo-2.zip", { "archive/pc/mod/foo.archive": "v2 archive", "r6/scripts/foo.reds": "// v1" });
  await runAction({ action: "download", game: "cyberpunk2077", archive_path: v1, name: "Foo Mod", mod_id: 42, version: "1.0" }, d);
  await runAction({ action: "install", plan_id: planIdOf(await runAction({ action: "plan", archive: "Foo-1.zip" }, d)) }, depsFor(env, { confirm: dialog(true) }));

  await runAction({ action: "download", game: "cyberpunk2077", archive_path: v2, name: "Foo Mod", mod_id: 42, version: "2.0" }, d);
  const planned = await runAction({ action: "plan", game: "cyberpunk2077", archive: "Foo-2.zip" }, d);
  assert.match(planned, /Detected replaces=foo-mod/);
  assert.match(planned, /Replaces: foo-mod/);

  const text = await runAction({ action: "install", plan_id: planIdOf(planned) }, depsFor(env, { confirm: dialog(true) }));
  assert.match(text, /^Installed Foo Mod \(foo-mod, 2\.0\)/);
  assert.match(text, /replaced 1\.0/);
  assert.equal(readFileSync(join(env.root, "archive/pc/mod/foo.archive"), "utf8"), "v2 archive");
  assert.equal(loadManifest("cyberpunk2077", "foo-mod", env.paths)?.previous?.nexus?.version, "1.0");
});

function mf(id: string, nexus?: Manifest["nexus"]): Manifest {
  return { game: "cyberpunk2077", id, name: id.toUpperCase(), installedAt: "2024-01-01T00:00:00Z", nexus, files: [], backups: [] };
}

test("update_check: update, up to date, unknown installed version, error; rate line", async (t) => {
  const env = setup(t);
  saveManifest(mf("alpha", { modId: 1, fileId: 10, version: "1.0" }), env.paths);
  saveManifest(mf("beta", { modId: 2, fileId: 20, version: "2.0" }), env.paths);
  saveManifest(mf("gamma", { modId: 3 }), env.paths);
  saveManifest(mf("delta", { modId: 4, fileId: 40, version: "4.0" }), env.paths);
  saveManifest(mf("local"), env.paths);
  saveManifest(mf("epsilon", { modId: 5, fileId: 50, version: "5.0" }), env.paths);

  const main = (fileId: number, version: string, uploadedAt: string) => ({
    fileId, name: `f${fileId}`, version, category: "MAIN", fileName: `f${fileId}.zip`, sizeKb: 1, uploadedAt,
  });
  const nexus = fakeNexus({
    rate: { hourlyRemaining: 80, hourlyReset: "2024-06-01T01:00:00Z", dailyRemaining: 900 },
    files: async (_game, modId) => {
      if (modId === 1) return { files: [main(10, "1.0", "2024-01-01T00:00:00Z"), main(11, "1.1", "2024-03-01T00:00:00Z")], updates: [{ oldFileId: 10, newFileId: 11 }] };
      if (modId === 2) return { files: [main(20, "2.0", "2024-01-01T00:00:00Z")], updates: [] };
      if (modId === 3) return { files: [main(30, "3.0", "2024-01-01T00:00:00Z")], updates: [] };
      // New upload not linked to the old file through file_updates.
      if (modId === 5) return { files: [main(50, "5.0", "2024-01-01T00:00:00Z"), main(51, "5.1", "2024-05-01T00:00:00Z")], updates: [] };
      throw new Error("Nexus API error 500");
    },
  });
  const text = await runAction({ action: "update_check", game: "cyberpunk2077" }, depsFor(env, { nexus }));
  assert.match(text, /\| cyberpunk2077 \| ALPHA \| 1\.0 \| update: 1\.0 → 1\.1 \(file_id 11\) \|/);
  assert.match(text, /\| cyberpunk2077 \| BETA \| 2\.0 \| up to date \|/);
  assert.match(text, /\| cyberpunk2077 \| GAMMA \| \? \| unknown installed version → 3\.0 \(file_id 30\) \|/);
  assert.match(text, /\| cyberpunk2077 \| DELTA \| 4\.0 \| Nexus API error 500 \|/);
  assert.match(text, /\| cyberpunk2077 \| EPSILON \| 5\.0 \| update: 5\.0 → 5\.1 \(file_id 51\) \|/);
  assert.doesNotMatch(text, /LOCAL/);
  assert.match(text, /hourly 80 left \(resets 2024-06-01T01:00:00Z\), daily 900 left/);
  // Outdated rows only, in manifest file order (alpha, epsilon, gamma), ready for one batch download.
  assert.match(text, /^Next: mods download game=cyberpunk2077 items=\[\{"mod_id":1,"file_id":11\},\{"mod_id":5,"file_id":51\},\{"mod_id":3,"file_id":30\}\]$/m);
});

test("unknown action and missing plan id are errors", async (t) => {
  const env = setup(t);
  await assert.rejects(runAction({ action: "nope" } as Params, depsFor(env)), /unknown action/);
  await assert.rejects(runAction({ action: "install" }, depsFor(env)), /install needs plan_id/);
});

// ---------- remove, dll_scan, dlssg ----------

const u16 = (x: string) => Buffer.from(x + "\0", "utf16le");

/** A PE-like buffer with a VS_VERSION_INFO block holding these StringFileInfo strings. */
function peBuf(strings: Record<string, string>): Buffer {
  const parts: Buffer[] = [Buffer.from("MZ"), u16("VS_VERSION_INFO")];
  for (const [key, value] of Object.entries(strings)) {
    parts.push(u16(key));
    if (parts.reduce((n, b) => n + b.length, 0) % 4 !== 0) parts.push(Buffer.alloc(2));
    parts.push(u16(value));
  }
  return Buffer.concat(parts);
}

const ASI_LOADER = { CompanyName: "ThirteenAG", FileDescription: "Ultimate ASI Loader", ProductName: "Ultimate-ASI-Loader-x64", FileVersion: "6.0.0" };
const DLSS_ENABLER = { ProductName: "DLSS Enabler", FileVersion: "1.60.00" };

/** Fake dlssg-run home (PI_MODS_DLSSG_HOME) with the files a real install has. */
function dlssgFixture(t: TestContext, env: Env): string {
  const base = join(env.dir, "dlssg");
  mkdirSync(join(base, "dlssg_sm86", "logs"), { recursive: true });
  writeFileSync(join(base, "VERSION"), "1.2.3\n");
  writeFileSync(join(base, "dlssg_sm86.ini"), "[Logging]\nLevel=0\n");
  writeFileSync(join(base, "dlssg-run"), "#!/bin/sh\n");
  chmodSync(join(base, "dlssg-run"), 0o755);
  writeFileSync(join(base, "dlssg_sm86", "dlssg_sm86.asi"), "asi");
  const saved = process.env.PI_MODS_DLSSG_HOME;
  process.env.PI_MODS_DLSSG_HOME = base;
  t.after(() => {
    if (saved === undefined) delete process.env.PI_MODS_DLSSG_HOME;
    else process.env.PI_MODS_DLSSG_HOME = saved;
  });
  return base;
}

/** Steam localconfig.vdf with the game's LaunchOptions (quotes escaped as Steam writes them). */
function steamLaunch(env: Env, options: string): void {
  const file = join(env.dir, "steam", "userdata", "123", "config", "localconfig.vdf");
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(
    file,
    [
      '"UserLocalConfigStore"',
      "{",
      '\t"Software"',
      "\t{",
      '\t\t"Valve"',
      "\t\t{",
      '\t\t\t"Steam"',
      "\t\t\t{",
      '\t\t\t\t"apps"',
      "\t\t\t\t{",
      '\t\t\t\t\t"1091500"',
      "\t\t\t\t\t{",
      `\t\t\t\t\t\t"LaunchOptions"\t\t"${options.replace(/"/g, '\\"')}"`,
      "\t\t\t\t\t}",
      "\t\t\t\t}",
      "\t\t\t}",
      "\t\t}",
      "\t}",
      "}",
      "",
    ].join("\n"),
  );
}

function expectedLaunch(base: string): string {
  return `WINEDLLOVERRIDES="winmm,version=n,b" DLSSG_PROXY=asi DLSSG_DIR=bin/x64 ${base}/dlssg-run %command% --launcher-skip`;
}

/** A game where dlssg-run has set everything up correctly, and Steam has the launch option. */
function dlssgGood(env: Env, base: string): void {
  writeFileSync(join(env.root, "bin/x64/version.dll"), peBuf(ASI_LOADER));
  mkdirSync(join(env.root, "bin/x64/plugins"), { recursive: true });
  symlinkSync(join(base, "dlssg_sm86", "dlssg_sm86.asi"), join(env.root, "bin/x64/plugins/dlssg_sm86.asi"));
  symlinkSync(join(base, "dlssg_sm86"), join(env.root, "bin/x64/dlssg_sm86"));
  steamLaunch(env, expectedLaunch(base));
  writeFileSync(join(base, "dlssg-run.log"), `started ${env.root}/bin/x64/Cyberpunk2077.exe\nother game\n`);
}

test("dlssg: a correct install reports links, a loader, matching launch options and the launch log", async (t) => {
  const env = setup(t);
  const base = dlssgFixture(t, env);
  dlssgGood(env, base);
  const out = await runAction({ action: "dlssg", game: "cyberpunk2077" }, depsFor(env));
  assert.match(out, /VERSION: 1\.2\.3/);
  assert.match(out, /dlssg-run \(executable\): present/);
  assert.match(out, /plugins\/dlssg_sm86\.asi: link to dlssg-run files \(ok\)/);
  assert.match(out, /bin\/x64\/dlssg_sm86: link to dlssg-run files \(ok\)/);
  assert.match(out, /dlssg_sm86\.ini: absent \(dlssg-run links it at launch\)/);
  assert.match(out, /ASI loader: bin\/x64\/version\.dll \(ok\)/);
  assert.match(out, /No conflicting or obsolete DLL files\./);
  assert.match(out, /account 123: matches/);
  assert.doesNotMatch(out, /set Steam/);
  assert.match(out, /started .*Cyberpunk2077\.exe/);
  assert.doesNotMatch(out, /other game/);
  assert.match(out, /no mod log yet; set \[Logging\] Level=2/);
});

test("dlssg: a real plugins/dlssg_sm86.asi is a CONFLICT; a DLSS Enabler dxgi.dll is listed under conflicts", async (t) => {
  const env = setup(t);
  const base = dlssgFixture(t, env);
  dlssgGood(env, base);
  rmSync(join(env.root, "bin/x64/plugins/dlssg_sm86.asi"));
  writeFileSync(join(env.root, "bin/x64/plugins/dlssg_sm86.asi"), "copy");
  writeFileSync(join(env.root, "bin/x64/dxgi.dll"), peBuf(DLSS_ENABLER));
  const out = await runAction({ action: "dlssg", game: "cyberpunk2077" }, depsFor(env));
  assert.match(out, /plugins\/dlssg_sm86\.asi: REAL FILE: dlssg-run will refuse \(CONFLICT\)/);
  assert.match(out, /- bin\/x64\/dxgi\.dll \(conflict\): DLSS Enabler/);
  assert.match(out, /Remove these first \(mods remove, after the operator agrees\)\./);
});

test("dlssg: no ASI loader or a missing plugins dir is a warning; a stale launch option is reported", async (t) => {
  const env = setup(t);
  const base = dlssgFixture(t, env);
  dlssgGood(env, base);
  rmSync(join(env.root, "bin/x64/version.dll"));
  steamLaunch(env, "DLSSG_PROXY=asi %command%");
  const out = await runAction({ action: "dlssg", game: "cyberpunk2077" }, depsFor(env));
  assert.match(out, /no ASI loader .*the \.asi will not load/);
  assert.match(out, /account 123: set Steam → Cyberpunk 2077 → Properties → Launch options to: /);
  rmSync(join(env.root, "bin/x64/plugins"), { recursive: true });
  const again = await runAction({ action: "dlssg", game: "cyberpunk2077" }, depsFor(env));
  assert.match(again, /bin\/x64\/plugins is missing: the \.asi will not load/);
});

test("dll_scan: tags, protected flag, links, vendor summary and the instruction block", async (t) => {
  const env = setup(t);
  const base = dlssgFixture(t, env);
  dlssgGood(env, base);
  writeFileSync(join(env.root, "bin/x64/dxgi.dll"), peBuf(DLSS_ENABLER));
  writeFileSync(join(env.root, "bin/x64/nvngx.dll"), peBuf({ CompanyName: "NVIDIA", FileDescription: "NGX" }));
  writeFileSync(join(env.root, "bin/x64/d3d12.dll"), peBuf({ CompanyName: "Microsoft Corporation" }));
  writeFileSync(join(env.root, "bin/x64/plugins/dlssg_to_fsr3_amd_is_experimental.asi"), peBuf({ ProductName: "x" }));
  writeFileSync(join(env.root, "bin/x64/plugins/readme.txt"), "not listed");
  const out = await runAction({ action: "dll_scan", game: "cyberpunk2077" }, depsFor(env));
  assert.match(out, /bin\/x64\/dxgi\.dll \| .* \| DLSS Enabler 1\.60\.00 \| .* \| conflict: DLSS Enabler: redirects/);
  assert.match(out, /bin\/x64\/version\.dll .*loader: keep \(loads CET and \.asi plugins\) \[protected\] \|/);
  assert.match(out, /bin\/x64\/plugins\/dlssg_sm86\.asi -> .*dlssg_sm86\.asi \| .*current: dlssg_sm86 via dlssg-run \(current\)/);
  assert.match(out, /plugins\/dlssg_to_fsr3_amd_is_experimental\.asi .*conflict: dlssg-to-fsr3/);
  assert.match(out, /vendor \/ game files \(2\): d3d12\.dll, nvngx\.dll/);
  assert.doesNotMatch(out, /readme\.txt/);
  assert.match(out, /Check for conflicting or obsolete DLL mods:/);
  assert.match(out, /Remove only after the operator agrees, with mods remove \(backed up; mods undo restores\)\.$/);
});

test("remove action: plan lists the files, install asks 'Remove N files', undo restores them", async (t) => {
  const env = setup(t);
  writeFileSync(join(env.root, "archive/pc/mod/junk.archive"), "junk");
  mkdirSync(join(env.root, "r6/scripts/Junk"), { recursive: true });
  writeFileSync(join(env.root, "r6/scripts/Junk/a.reds"), "aaa");
  const text = await runAction(
    { action: "remove", game: "cyberpunk2077", name: "Junk", paths: ["archive/pc/mod/junk.archive", "r6/scripts/Junk"] },
    depsFor(env),
  );
  assert.match(text, /^## Remove: Junk/);
  assert.match(text, /Ask the operator, then call mods install plan_id=p-/);
  const id = planIdOf(text);
  assert.equal(existsSync(join(env.root, "archive/pc/mod/junk.archive")), true, "plan writes nothing");

  const asked: string[] = [];
  const done = await runAction({ action: "install", plan_id: id }, depsFor(env, { confirm: dialog(true, asked) }));
  assert.match(asked[0], /^Remove Junk\?/);
  assert.match(asked[0], /Remove 2 files/);
  assert.match(done, /Installed Junk \(removed-junk\)/);
  assert.equal(existsSync(join(env.root, "archive/pc/mod/junk.archive")), false);

  await runAction({ action: "undo", game: "cyberpunk2077", id: "removed-junk" }, depsFor(env, { confirm: dialog(true) }));
  assert.equal(readFileSync(join(env.root, "archive/pc/mod/junk.archive"), "utf8"), "junk");
  assert.equal(readFileSync(join(env.root, "r6/scripts/Junk/a.reds"), "utf8"), "aaa");
  assert.equal(loadManifest("cyberpunk2077", "removed-junk", env.paths), undefined);
});
