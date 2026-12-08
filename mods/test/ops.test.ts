import { test } from "node:test";
import assert from "node:assert/strict";
import {
  existsSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  symlinkSync,
  chmodSync,
  writeFileSync,
} from "node:fs";
import { dirname, join } from "node:path";
import type { TestContext } from "node:test";
import { GAMES, statePaths } from "../lib/config.ts";
import { loadManifest, slug } from "../lib/manifest.ts";
import type { GameInfo, Manifest, Plan, StatePaths } from "../lib/types.ts";
import {
  adopt,
  formatPlan,
  install,
  listInstalled,
  loadPlan,
  makePlan,
  scan,
  undo,
} from "../lib/ops.ts";

type PlanInput = Parameters<typeof makePlan>[0];

interface Env {
  dir: string;
  root: string;
  game: GameInfo;
  paths: StatePaths;
}

function fresh(t: TestContext): string {
  const dir = mkdtempSync("/tmp/pi-mods-test-");
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

/** Fake Cyberpunk install with the dirs of the real game, a protected dll and a symlink that points outside. */
function setup(t: TestContext): Env {
  const dir = fresh(t);
  const root = join(dir, "game");
  for (const d of ["archive/pc/mod", "r6/scripts", "bin/x64", "red4ext/plugins"]) {
    mkdirSync(join(root, d), { recursive: true });
  }
  writeFileSync(join(root, "bin/x64/version.dll"), "orig dll");
  writeFileSync(join(dir, "outside.ini"), "outside");
  symlinkSync(join(dir, "outside.ini"), join(root, "bin/x64/dlssg_sm86.ini"));

  const home = join(dir, "home");
  mkdirSync(home);
  writeFileSync(join(home, "config.json"), JSON.stringify({ gameRoots: { cyberpunk2077: root } }));
  const saved: Record<string, string | undefined> = {
    PI_MODS_HOME: process.env.PI_MODS_HOME,
    PI_MODS_STEAM_ROOT: process.env.PI_MODS_STEAM_ROOT,
  };
  process.env.PI_MODS_HOME = home;
  process.env.PI_MODS_STEAM_ROOT = join(dir, "steam");
  t.after(() => {
    for (const [k, v] of Object.entries(saved)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  });
  return { dir, root, game: { ...GAMES.cyberpunk2077, root }, paths: statePaths(home) };
}

let seq = 0;
/** Extracted-archive dir with the given files (rel path -> content). */
function stage(env: Env, files: Record<string, string>): string {
  const dir = join(env.dir, `stage-${++seq}`);
  mkdirSync(dir, { recursive: true });
  for (const [rel, content] of Object.entries(files)) {
    mkdirSync(dirname(join(dir, rel)), { recursive: true });
    writeFileSync(join(dir, rel), content);
  }
  return dir;
}

function planFor(env: Env, staging: string, name: string, extra: Partial<PlanInput> = {}): Plan {
  return makePlan({ game: env.game, staging, name, ...extra }, env.paths);
}

function gameFile(env: Env, rel: string, content: string): void {
  mkdirSync(dirname(join(env.root, rel)), { recursive: true });
  writeFileSync(join(env.root, rel), content);
}

function read(path: string): string {
  return readFileSync(path, "utf8");
}

function byTo(a: { to: string }, b: { to: string }): number {
  return a.to < b.to ? -1 : a.to > b.to ? 1 : 0;
}

test("path escape: bad mappings throw and write nothing", (t) => {
  const env = setup(t);
  const staging = stage(env, { "a.txt": "a" });
  const outside = join(env.dir, "outside-dir");
  mkdirSync(outside);
  symlinkSync(outside, join(env.root, "link"));
  const bad: [string, string][] = [
    ["a.txt", "../x"],
    ["a.txt", "/abs/x"],
    ["a.txt", "C:\\x"],
    ["a.txt", "link/a.txt"],
    ["nope.txt", "archive/pc/mod/nope.txt"],
    ["../a.txt", "archive/pc/mod/a.txt"],
  ];
  for (const [from, to] of bad) {
    assert.throws(
      () => planFor(env, staging, "Bad", { mappings: [{ from, to }] }),
      Error,
      `mapping ${from} -> ${to} should throw`,
    );
  }
  assert.deepEqual(readdirSync(outside), []);
  assert.equal(existsSync(join(env.root, "archive/pc/mod/a.txt")), false);
  assert.equal(existsSync(join(env.dir, "x")), false);
});

test("protected targets are skipped and never touched", async (t) => {
  const env = setup(t);
  const staging = stage(env, {
    "dll.bin": "evil",
    "ini.txt": "evil",
    "ok.archive": "ok",
  });
  const plan = planFor(env, staging, "Protect Test", {
    mappings: [
      { from: "dll.bin", to: "bin/x64/version.dll" },
      { from: "ini.txt", to: "bin/x64/dlssg_sm86.ini" },
      { from: "ok.archive", to: "archive/pc/mod/ok.archive" },
    ],
  });
  assert.deepEqual(plan.skipped.map((s) => s.reason), ["protected", "protected"]);
  assert.equal(plan.items.length, 1);
  await install(plan.id, {}, env.paths);
  assert.equal(read(join(env.root, "bin/x64/version.dll")), "orig dll");
  assert.equal(lstatSync(join(env.root, "bin/x64/dlssg_sm86.ini")).isSymbolicLink(), true);
  assert.equal(read(join(env.dir, "outside.ini")), "outside");
  assert.equal(read(join(env.root, "archive/pc/mod/ok.archive")), "ok");
});

test("default mapping: wrapper dir unwrapped, game dirs kept, loose files by extension, readme skipped", (t) => {
  const env = setup(t);
  const staging = stage(env, {
    "MyMod-1.0/archive/pc/mod/x.archive": "x",
    "MyMod-1.0/r6/scripts/My/x.reds": "r",
    "MyMod-1.0/readme.txt": "readme",
    "MyMod-1.0/y.archive": "y",
  });
  const plan = planFor(env, staging, "My Mod", { archive: "MyMod-1.0.7z" });
  assert.equal(plan.modId, "my-mod");
  assert.deepEqual(
    [...plan.items].sort(byTo).map((i) => [i.from, i.to, i.action]),
    [
      ["MyMod-1.0/archive/pc/mod/x.archive", "archive/pc/mod/x.archive", "add"],
      ["MyMod-1.0/y.archive", "archive/pc/mod/y.archive", "add"],
      ["MyMod-1.0/r6/scripts/My/x.reds", "r6/scripts/My/x.reds", "add"],
    ],
  );
  assert.deepEqual(plan.skipped, [{ path: "MyMod-1.0/readme.txt", reason: "not mapped" }]);
  assert.equal(loadPlan(plan.id, env.paths).id, plan.id);

  const text = formatPlan(plan);
  assert.match(text, /Files: 3 \(add 3, overwrite 0, conflict 0, same 0\)/);
  assert.match(text, /\| add \| archive\/pc\/mod\/y\.archive \| MyMod-1\.0\/y\.archive \|/);
  assert.match(text, /readme\.txt: not mapped/);
});

test("default mapping refuses an archive with nothing mappable", (t) => {
  const env = setup(t);
  const staging = stage(env, { "readme.txt": "r", "docs/x.md": "d" });
  assert.throws(() => planFor(env, staging, "Nothing"), /no default mapping; pass mappings/);
});

test("overwrite: old file backed up, undo restores it exactly and deletes the manifest", async (t) => {
  const env = setup(t);
  gameFile(env, "archive/pc/mod/a.archive", "old");
  const staging = stage(env, { "a.archive": "new" });
  const plan = planFor(env, staging, "Over", { mappings: [{ from: "a.archive", to: "archive/pc/mod/a.archive" }] });
  assert.equal(plan.items[0].action, "overwrite");
  const m = await install(plan.id, {}, env.paths);
  assert.equal(read(join(env.root, "archive/pc/mod/a.archive")), "new");
  assert.equal(m.backups.length, 1);
  assert.equal(read(m.backups[0].backup), "old");
  assert.equal(loadManifest("cyberpunk2077", "over", env.paths)?.backups[0].path, "archive/pc/mod/a.archive");

  const result = await undo(env.game, "over", {}, env.paths);
  assert.deepEqual(result.restored, ["archive/pc/mod/a.archive"]);
  assert.equal(read(join(env.root, "archive/pc/mod/a.archive")), "old");
  assert.equal(loadManifest("cyberpunk2077", "over", env.paths), undefined);
});

test("conflict: refused without allowConflicts, then taken over and given back on undo", async (t) => {
  const env = setup(t);
  const stageA = stage(env, { "a.archive": "A" });
  const planA = planFor(env, stageA, "Mod A", {
    mappings: [{ from: "a.archive", to: "archive/pc/mod/shared.archive" }],
  });
  await install(planA.id, {}, env.paths);

  const stageB = stage(env, { "shared.archive": "B" });
  const planB = planFor(env, stageB, "Mod B", { mappings: [{ from: "shared.archive", to: "archive/pc/mod/shared.archive" }] });
  assert.equal(planB.items[0].action, "conflict");
  assert.equal(planB.items[0].owner, "mod-a");
  const text = formatPlan(planB);
  assert.match(text, /conflict \(owner: mod-a\)/);
  assert.match(text, /conflict 1/);

  await assert.rejects(install(planB.id, {}, env.paths), /conflicts/);
  assert.equal(read(join(env.root, "archive/pc/mod/shared.archive")), "A");
  assert.ok(loadManifest("cyberpunk2077", "mod-a", env.paths)?.files.some((f) => f.path === "archive/pc/mod/shared.archive"));

  await install(planB.id, { allowConflicts: true }, env.paths);
  assert.equal(read(join(env.root, "archive/pc/mod/shared.archive")), "B");
  const a = loadManifest("cyberpunk2077", "mod-a", env.paths) as Manifest;
  assert.equal(a.files.some((f) => f.path === "archive/pc/mod/shared.archive"), false);
  const b = loadManifest("cyberpunk2077", "mod-b", env.paths) as Manifest;
  assert.deepEqual(b.backups.map((x) => [x.path, x.owner]), [["archive/pc/mod/shared.archive", "mod-a"]]);

  await undo(env.game, "mod-b", {}, env.paths);
  assert.equal(read(join(env.root, "archive/pc/mod/shared.archive")), "A");
  const a2 = loadManifest("cyberpunk2077", "mod-a", env.paths) as Manifest;
  assert.ok(a2.files.some((f) => f.path === "archive/pc/mod/shared.archive"));
});

test("planning an already installed mod without replaces throws", async (t) => {
  const env = setup(t);
  const st = stage(env, { "a.archive": "A" });
  const plan = planFor(env, st, "Twice", { mappings: [{ from: "a.archive", to: "archive/pc/mod/a.archive" }] });
  await install(plan.id, {}, env.paths);
  assert.throws(
    () => planFor(env, st, "Twice", { mappings: [{ from: "a.archive", to: "archive/pc/mod/a.archive" }] }),
    /already installed/,
  );
});

test("update: removals listed, old file backed up, undo restores v1 exactly", async (t) => {
  const env = setup(t);
  const st1 = stage(env, { "a.archive": "a1", "b.archive": "b1", "c.archive": "c1" });
  const map1 = [
    { from: "a.archive", to: "archive/pc/mod/a.archive" },
    { from: "b.archive", to: "archive/pc/mod/b.archive" },
    { from: "c.archive", to: "archive/pc/mod/c.archive" },
  ];
  const plan1 = planFor(env, st1, "Mod X", { mappings: map1 });
  await install(plan1.id, {}, env.paths);
  const v1 = loadManifest("cyberpunk2077", "mod-x", env.paths) as Manifest;

  const st2 = stage(env, { "a.archive": "a2", "b.archive": "b2", "d.archive": "d2" });
  const plan2 = planFor(env, st2, "Mod X", {
    replaces: "mod-x",
    mappings: [
      { from: "a.archive", to: "archive/pc/mod/a.archive" },
      { from: "b.archive", to: "archive/pc/mod/b.archive" },
      { from: "d.archive", to: "archive/pc/mod/d.archive" },
    ],
  });
  assert.deepEqual(plan2.removals, [{ path: "archive/pc/mod/c.archive", owner: "mod-x" }]);

  const m2 = await install(plan2.id, {}, env.paths);
  assert.equal(existsSync(join(env.root, "archive/pc/mod/c.archive")), false);
  assert.equal(read(join(env.root, "archive/pc/mod/d.archive")), "d2");
  assert.equal(read(join(env.root, "archive/pc/mod/a.archive")), "a2");
  assert.deepEqual(m2.previous, v1);

  const result = await undo(env.game, "mod-x", {}, env.paths);
  assert.equal(result.reverted, true);
  assert.equal(read(join(env.root, "archive/pc/mod/a.archive")), "a1");
  assert.equal(read(join(env.root, "archive/pc/mod/b.archive")), "b1");
  assert.equal(read(join(env.root, "archive/pc/mod/c.archive")), "c1");
  assert.equal(existsSync(join(env.root, "archive/pc/mod/d.archive")), false);
  assert.deepEqual(loadManifest("cyberpunk2077", "mod-x", env.paths), v1);
});

test("undo refuses a modified installed file unless forced", async (t) => {
  const env = setup(t);
  const st = stage(env, { "a.archive": "A" });
  const plan = planFor(env, st, "Edited", { mappings: [{ from: "a.archive", to: "archive/pc/mod/a.archive" }] });
  await install(plan.id, {}, env.paths);
  const file = join(env.root, "archive/pc/mod/a.archive");
  writeFileSync(file, "tampered");

  await assert.rejects(undo(env.game, "edited", {}, env.paths), /changed since install/);
  assert.equal(read(file), "tampered");
  assert.ok(loadManifest("cyberpunk2077", "edited", env.paths));

  await undo(env.game, "edited", { force: true }, env.paths);
  assert.equal(existsSync(file), false);
  assert.equal(loadManifest("cyberpunk2077", "edited", env.paths), undefined);
});

test("identical content is 'same': recorded, backed up, and still there after undo", async (t) => {
  const env = setup(t);
  gameFile(env, "archive/pc/mod/a.archive", "same");
  const st = stage(env, { "a.archive": "same" });
  const plan = planFor(env, st, "Same", { mappings: [{ from: "a.archive", to: "archive/pc/mod/a.archive" }] });
  assert.equal(plan.items[0].action, "same");
  const m = await install(plan.id, {}, env.paths);
  assert.deepEqual(m.backups.map((b) => b.path), ["archive/pc/mod/a.archive"]);
  assert.deepEqual(m.files.map((f) => f.path), ["archive/pc/mod/a.archive"]);
  assert.equal(read(join(env.root, "archive/pc/mod/a.archive")), "same");
  await undo(env.game, m.id, {}, env.paths);
  assert.equal(read(join(env.root, "archive/pc/mod/a.archive")), "same");
});

test("mapping targets: root, a dir with trailing slash, an existing dir", async (t) => {
  const env = setup(t);
  const st = stage(env, { "a.archive": "a", "b.archive": "b", "pack/r6/scripts/P/p.reds": "p" });
  const plan = planFor(env, st, "Targets", {
    mappings: [
      { from: "a.archive", to: "archive/pc/mod/" },
      { from: "b.archive", to: "archive/pc/mod" },
      { from: "pack", to: "." },
    ],
  });
  assert.deepEqual(plan.items.map((i) => i.to).sort(), ["archive/pc/mod/a.archive", "archive/pc/mod/b.archive", "r6/scripts/P/p.reds"]);
});

test("bad manifest ids and game domains are refused", async (t) => {
  const env = setup(t);
  await assert.rejects(undo(env.game, "../../etc", {}, env.paths), /bad mod id/);
  await assert.rejects(adopt({ game: env.game, name: "x", id: "../x", paths: ["archive/pc/mod"] }, env.paths), /bad mod id/);
});

test("update keep: listed old files stay on disk and leave the manifest", async (t) => {
  const env = setup(t);
  const st1 = stage(env, { "mods/M/init.lua": "v1", "mods/M/settings.json": "{}" });
  const p1 = planFor(env, st1, "Keep", { mappings: [{ from: "mods/M", to: "bin/x64/plugins/cyber_engine_tweaks/mods/M" }] });
  await install(p1.id, {}, env.paths);
  const st2 = stage(env, { "mods/M/init.lua": "v2" });
  const p2 = planFor(env, st2, "Keep", {
    replaces: "keep",
    keep: ["bin/x64/plugins/cyber_engine_tweaks/mods/M/settings.json"],
    mappings: [{ from: "mods/M", to: "bin/x64/plugins/cyber_engine_tweaks/mods/M" }],
  });
  assert.deepEqual(p2.removals, []);
  const m = await install(p2.id, {}, env.paths);
  assert.equal(read(join(env.root, "bin/x64/plugins/cyber_engine_tweaks/mods/M/settings.json")), "{}");
  assert.deepEqual(m.files.map((f) => f.path), ["bin/x64/plugins/cyber_engine_tweaks/mods/M/init.lua"]);
});

test("rollback: a failure midway undoes earlier writes and saves no manifest", async (t) => {
  if (process.getuid?.() === 0) {
    t.skip("root ignores directory permissions");
    return;
  }
  const env = setup(t);
  gameFile(env, "archive/pc/mod/a.archive", "old");
  const locked = join(env.root, "r6/scripts/Locked");
  mkdirSync(locked);
  const st = stage(env, { "a.archive": "new", "x.reds": "x" });
  const plan = planFor(env, st, "Roll", {
    mappings: [
      { from: "a.archive", to: "archive/pc/mod/a.archive" },
      { from: "x.reds", to: "r6/scripts/Locked/x.reds" },
    ],
  });
  chmodSync(locked, 0o555);
  try {
    await assert.rejects(install(plan.id, {}, env.paths));
  } finally {
    chmodSync(locked, 0o755);
  }
  assert.equal(read(join(env.root, "archive/pc/mod/a.archive")), "old");
  assert.deepEqual(readdirSync(locked), []);
  assert.equal(loadManifest("cyberpunk2077", "roll", env.paths), undefined);
  assert.equal(existsSync(join(env.paths.backups("cyberpunk2077"), plan.id)), false);
});

test("adopt: records hashes, refuses protected, symlink, missing and owned paths; undo keeps copies", async (t) => {
  const env = setup(t);
  gameFile(env, "archive/pc/mod/mine.archive", "m");
  gameFile(env, "r6/scripts/Adopt/a.reds", "a");
  gameFile(env, "r6/scripts/Adopt/b.reds", "b");

  await assert.rejects(adopt({ game: env.game, name: "Bad", paths: ["bin/x64/version.dll"] }, env.paths), /protected/);
  await assert.rejects(adopt({ game: env.game, name: "Bad", paths: ["bin/x64/dlssg_sm86.ini"] }, env.paths));
  await assert.rejects(adopt({ game: env.game, name: "Bad", paths: ["archive/pc/mod/none.archive"] }, env.paths), /not found/);

  const m = await adopt(
    { game: env.game, name: "Adopted", paths: ["archive/pc/mod/mine.archive", "r6/scripts/Adopt"] },
    env.paths,
  );
  assert.equal(m.adopted, true);
  assert.deepEqual(m.backups, []);
  assert.deepEqual(
    m.files.map((f) => f.path),
    ["archive/pc/mod/mine.archive", "r6/scripts/Adopt/a.reds", "r6/scripts/Adopt/b.reds"],
  );
  assert.equal(m.files[0].size, 1);
  assert.match(m.files[0].sha256, /^[0-9a-f]{64}$/);

  await assert.rejects(
    adopt({ game: env.game, name: "Again", paths: ["archive/pc/mod/mine.archive"] }, env.paths),
    /already owned/,
  );

  const result = await undo(env.game, "adopted", {}, env.paths);
  assert.equal(result.removed.length, 3);
  assert.equal(existsSync(join(env.root, "archive/pc/mod/mine.archive")), false);
  const undoDirs = readdirSync(env.paths.backups("cyberpunk2077")).filter((d) => d.startsWith("undo-adopted-"));
  assert.equal(undoDirs.length, 1);
  const kept = join(env.paths.backups("cyberpunk2077"), undoDirs[0]);
  assert.equal(read(join(kept, "archive/pc/mod/mine.archive")), "m");
  assert.equal(read(join(kept, "r6/scripts/Adopt/b.reds")), "b");
});

test("scan: groups by name or folder, skips owned and protected files", async (t) => {
  const env = setup(t);
  gameFile(env, "archive/pc/mod/EquipmentEx.archive", "e");
  gameFile(env, "archive/pc/mod/EquipmentEx.archive.xl", "x");
  gameFile(env, "archive/pc/mod/Other.archive", "o");
  gameFile(env, "archive/pc/mod/Owned.archive", "w");
  gameFile(env, "archive/pc/mod/Keep.archive", "k");
  gameFile(env, "r6/scripts/Foo/a.reds", "a");
  gameFile(env, "r6/scripts/Foo/b.reds", "b");
  gameFile(env, "bin/x64/plugins/cyber_engine_tweaks/mods/Cet/init.lua", "c");
  await adopt({ game: env.game, name: "Owner", paths: ["archive/pc/mod/Owned.archive"] }, env.paths);
  const game = { ...env.game, protected: [...env.game.protected, "archive/pc/mod/Keep.archive"] };

  assert.deepEqual(scan(game, env.paths), [
    { group: "EquipmentEx", files: ["archive/pc/mod/EquipmentEx.archive", "archive/pc/mod/EquipmentEx.archive.xl"] },
    { group: "Other", files: ["archive/pc/mod/Other.archive"] },
    { group: "bin/x64/plugins/cyber_engine_tweaks/mods/Cet", files: ["bin/x64/plugins/cyber_engine_tweaks/mods/Cet/init.lua"] },
    { group: "r6/scripts/Foo", files: ["r6/scripts/Foo/a.reds", "r6/scripts/Foo/b.reds"] },
  ]);
  assert.deepEqual(
    listInstalled("cyberpunk2077", env.paths).map((x) => [x.id, x.files, x.adopted]),
    [["owner", 1, true]],
  );
});

test("FOMOD: default selection drives the files, options are listed", async (t) => {
  const env = setup(t);
  const xml = `<?xml version="1.0"?>
<config>
  <moduleName>X</moduleName>
  <requiredInstallFiles>
    <file source="core/x.archive" destination="archive/pc/mod/x.archive" priority="0"/>
  </requiredInstallFiles>
  <installSteps>
    <installStep name="Main">
      <optionalFileGroups>
        <group name="Pick" type="SelectExactlyOne">
          <plugins>
            <plugin name="A">
              <description>a</description>
              <files><file source="optA/a.reds" destination="r6/scripts/X/a.reds" priority="0"/></files>
              <typeDescriptor><type name="Recommended"/></typeDescriptor>
            </plugin>
            <plugin name="B">
              <description>b</description>
              <files><file source="optB/b.reds" destination="r6/scripts/X/b.reds" priority="0"/></files>
              <typeDescriptor><type name="Optional"/></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
  </installSteps>
</config>`;
  const st = stage(env, {
    "fomod/ModuleConfig.xml": xml,
    "core/x.archive": "x",
    "optA/a.reds": "a",
    "optB/b.reds": "b",
  });
  const plan = planFor(env, st, "Fomod Mod");
  assert.deepEqual(plan.fomod, { options: ["Pick: A"] });
  assert.deepEqual(
    [...plan.items].sort(byTo).map((i) => [i.from, i.to]),
    [
      ["core/x.archive", "archive/pc/mod/x.archive"],
      ["optA/a.reds", "r6/scripts/X/a.reds"],
    ],
  );
  assert.match(formatPlan(plan), /- Pick: A/);
});

test("formatPlan summarizes add rows per dir above 60 rows", (t) => {
  const env = setup(t);
  const files: Record<string, string> = {};
  for (let i = 0; i < 65; i++) files[`archive/pc/mod/f${i}.archive`] = `${i}`;
  const plan = planFor(env, stage(env, files), "Many");
  const text = formatPlan(plan);
  assert.match(text, /\| add \| archive\/pc\/mod\/ \| 65 files \|/);
  assert.doesNotMatch(text, /\| add \| archive\/pc\/mod\/f0\.archive/);
  assert.equal(slug("My Mod (v2)!"), "my-mod-v2");
});

test("remove: two files and a dir are backed up, deleted, and undo restores them exactly", async (t) => {
  const env = setup(t);
  gameFile(env, "archive/pc/mod/old1.archive", "one");
  gameFile(env, "archive/pc/mod/old2.archive", "two");
  gameFile(env, "r6/scripts/Old/a.reds", "aaa");
  gameFile(env, "r6/scripts/Old/b.reds", "bbb");
  const plan = planFor(env, "", "Old stuff", { remove: ["archive/pc/mod/old1.archive", "archive/pc/mod/old2.archive", "r6/scripts/Old"] });
  assert.equal(plan.modId, "removed-old-stuff");
  assert.deepEqual(plan.items, []);
  assert.deepEqual(
    plan.removals.map((r) => r.path).sort(),
    ["archive/pc/mod/old1.archive", "archive/pc/mod/old2.archive", "r6/scripts/Old/a.reds", "r6/scripts/Old/b.reds"],
  );
  assert.ok(plan.removals.every((r) => r.owner === ""));
  assert.match(formatPlan(plan), /^## Remove: Old stuff/);

  const m = await install(plan.id, {}, env.paths);
  assert.deepEqual(m.files, []);
  assert.equal(m.backups.length, 4);
  assert.equal(existsSync(join(env.root, "archive/pc/mod/old1.archive")), false);
  assert.equal(existsSync(join(env.root, "r6/scripts/Old")), false);
  assert.ok(loadManifest("cyberpunk2077", "removed-old-stuff", env.paths));

  const result = await undo(env.game, "removed-old-stuff", {}, env.paths);
  assert.equal(result.restored.length, 4);
  assert.equal(read(join(env.root, "archive/pc/mod/old1.archive")), "one");
  assert.equal(read(join(env.root, "archive/pc/mod/old2.archive")), "two");
  assert.equal(read(join(env.root, "r6/scripts/Old/a.reds")), "aaa");
  assert.equal(read(join(env.root, "r6/scripts/Old/b.reds")), "bbb");
  assert.equal(loadManifest("cyberpunk2077", "removed-old-stuff", env.paths), undefined);
});

test("remove refuses owned, protected, symlinked, missing and empty requests", async (t) => {
  const env = setup(t);
  gameFile(env, "archive/pc/mod/mine.archive", "m");
  await adopt({ game: env.game, name: "Mine", paths: ["archive/pc/mod/mine.archive"] }, env.paths);
  gameFile(env, "archive/pc/mod/keep.archive", "k");
  symlinkSync(join(env.dir, "outside.ini"), join(env.root, "archive/pc/mod/link.archive"));
  gameFile(env, "r6/scripts/Lnk/x.reds", "x");
  symlinkSync(join(env.dir, "outside.ini"), join(env.root, "r6/scripts/Lnk/y.reds"));
  const cases: [string[], RegExp][] = [
    [["archive/pc/mod/mine.archive"], /owned by mine: use mods undo id=mine/],
    [["bin/x64/version.dll"], /protected/],
    [["archive/pc/mod/link.archive"], /symlink/],
    [["r6/scripts/Lnk"], /symlink refused/],
    [["archive/pc/mod/none.archive"], /not found/],
    [[], /remove needs paths/],
  ];
  for (const [remove, want] of cases) {
    assert.throws(() => planFor(env, "", "Bad remove", { remove }), want, JSON.stringify(remove));
  }
  assert.equal(read(join(env.root, "archive/pc/mod/keep.archive")), "k");
  assert.equal(read(join(env.root, "archive/pc/mod/mine.archive")), "m");
});
