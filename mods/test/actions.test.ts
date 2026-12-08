import { test } from "node:test";
import assert from "node:assert/strict";
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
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
  assert.deepEqual(opened, ["https://www.nexusmods.com/cyberpunk2077/mods/42?tab=files&file_id=7"]);
  assert.ok(progress.some((p) => p.includes("Waiting for the nxm link")));
  assert.deepEqual(links, [{ modId: 42, fileId: 7, nxm: { key: "abc", expires } }]);
  assert.ok(existsSync(join(env.paths.archives("cyberpunk2077"), "TestMod-1.0.zip")));
  assert.ok(existsSync(join(env.paths.staging("cyberpunk2077"), "testmod-1-0", "archive/pc/mod/foo.archive")));
  assert.equal(stagedJson(env, "testmod-1-0").nexus.modId, 42);
  assert.equal(existsSync(env.paths.queue), false); // the used link was taken out of the queue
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
});

test("unknown action and missing plan id are errors", async (t) => {
  const env = setup(t);
  await assert.rejects(runAction({ action: "nope" } as Params, depsFor(env)), /unknown action/);
  await assert.rejects(runAction({ action: "install" }, depsFor(env)), /install needs plan_id/);
});
