import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";
import { findGameRoot, parseVdf, resolveGame } from "../lib/steam.ts";

// Fresh dir per test; removed when the test ends.
function fresh(t: TestContext): string {
  const dir = mkdtempSync("/tmp/pi-mods-test-");
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

// Point the module at a fake Steam root and a fake state home (never the real ones).
function sandbox(t: TestContext): { steam: string; home: string } {
  const dir = fresh(t);
  const steam = join(dir, "steam");
  const home = join(dir, "home");
  mkdirSync(join(steam, "steamapps"), { recursive: true });
  mkdirSync(home);
  for (const [key, value] of Object.entries({ PI_MODS_STEAM_ROOT: steam, PI_MODS_HOME: home })) {
    const prev = process.env[key];
    process.env[key] = value;
    t.after(() => {
      if (prev === undefined) delete process.env[key];
      else process.env[key] = prev;
    });
  }
  return { steam, home };
}

// Same shape as a real libraryfolders.vdf (tabs, quoted keys, nested apps block).
const LIBRARYFOLDERS = `"libraryfolders"
{
\t"0"
\t{
\t\t"path"\t\t"/home/x/.local/share/Steam"
\t\t"label"\t\t""
\t\t"apps"
\t\t{
\t\t\t"228980"\t\t"673707549"
\t\t\t"1091500"\t\t"81431334107"
\t\t}
\t}
\t"1"
\t{
\t\t"path"\t\t"/mnt/games/SteamLibrary"
\t\t"apps"
\t\t{
\t\t\t"1091500"\t\t"81431334107"
\t\t}
\t}
}
`;

const APPMANIFEST = `"AppState"
{
\t"appid"\t\t"1091500"
\t"universe"\t\t"1"
\t"name"\t\t"Cyberpunk 2077"
\t"installdir"\t\t"Cyberpunk 2077"
\t"InstalledDepots"
\t{
\t\t"1091501"
\t\t{
\t\t\t"manifest"\t\t"3524634124112875626"
\t\t}
\t}
}
`;

test("parseVdf reads a libraryfolders.vdf with nested blocks", () => {
  const lib = parseVdf(LIBRARYFOLDERS).libraryfolders;
  assert.equal(lib["0"].path, "/home/x/.local/share/Steam");
  assert.equal(lib["0"].label, "");
  assert.equal(lib["0"].apps["1091500"], "81431334107");
  assert.equal(lib["1"].path, "/mnt/games/SteamLibrary");
});

test("parseVdf reads an appmanifest and nested depots", () => {
  const app = parseVdf(APPMANIFEST).AppState;
  assert.equal(app.appid, "1091500");
  assert.equal(app.installdir, "Cyberpunk 2077");
  assert.equal(app.InstalledDepots["1091501"].manifest, "3524634124112875626");
});

test("parseVdf unescapes backslashes and quotes in values", () => {
  const vdf = `"k"\n{\n\t"path"\t\t"D:\\\\Games\\\\Steam"\n\t"quote"\t\t"say \\"hi\\""\n}\n`;
  const k = parseVdf(vdf).k;
  assert.equal(k.path, "D:\\Games\\Steam");
  assert.equal(k.quote, 'say "hi"');
});

test("parseVdf accepts an empty document and a leading BOM", () => {
  assert.deepEqual(parseVdf(""), {});
  assert.deepEqual(parseVdf('\uFEFF"a" "b"'), { a: "b" });
});

test("parseVdf rejects malformed input", () => {
  assert.throws(() => parseVdf('"a"\n{\n\t"b" "c"\n'), /missing \}/);
  assert.throws(() => parseVdf('"a" "unterminated'), /unterminated string/);
  assert.throws(() => parseVdf('"a" "b" }'), /unexpected \}/);
  assert.throws(() => parseVdf('"a"\n}\n'), /expected a value for "a"/);
  assert.throws(() => parseVdf('b "c"'), /expected a quoted key/);
});

test("findGameRoot finds the game in a second library listed in libraryfolders.vdf", (t) => {
  const { steam } = sandbox(t);
  const lib2 = join(fresh(t), "SteamLibrary");
  writeFileSync(join(steam, "steamapps", "libraryfolders.vdf"), LIBRARYFOLDERS.replace("/mnt/games/SteamLibrary", lib2));
  mkdirSync(join(lib2, "steamapps", "common", "Cyberpunk 2077"), { recursive: true });
  writeFileSync(join(lib2, "steamapps", "appmanifest_1091500.acf"), APPMANIFEST);

  assert.equal(findGameRoot("1091500", steam), join(lib2, "steamapps", "common", "Cyberpunk 2077"));
});

test("findGameRoot uses the main Steam root when there is no libraryfolders.vdf", (t) => {
  const { steam } = sandbox(t);
  mkdirSync(join(steam, "steamapps", "common", "Cyberpunk 2077"), { recursive: true });
  writeFileSync(join(steam, "steamapps", "appmanifest_1091500.acf"), APPMANIFEST);

  assert.equal(findGameRoot("1091500", steam), join(steam, "steamapps", "common", "Cyberpunk 2077"));
});

test("findGameRoot returns undefined when the manifest exists but the install folder does not", (t) => {
  const { steam } = sandbox(t);
  writeFileSync(join(steam, "steamapps", "appmanifest_1091500.acf"), APPMANIFEST);

  assert.equal(findGameRoot("1091500", steam), undefined);
  assert.equal(findGameRoot("999999", steam), undefined);
});

test("resolveGame returns the table entry with the root found in Steam", (t) => {
  const { steam } = sandbox(t);
  mkdirSync(join(steam, "steamapps", "common", "Cyberpunk 2077"), { recursive: true });
  writeFileSync(join(steam, "steamapps", "appmanifest_1091500.acf"), APPMANIFEST);

  const game = resolveGame("cyberpunk2077");
  assert.equal(game.domain, "cyberpunk2077");
  assert.equal(game.appid, "1091500");
  assert.equal(game.name, "Cyberpunk 2077");
  assert.equal(game.root, join(steam, "steamapps", "common", "Cyberpunk 2077"));
  assert.equal(game.fomodBase, "");
});

test("resolveGame prefers gameRoots from config.json over the Steam lookup", (t) => {
  const { home } = sandbox(t);
  const custom = join(fresh(t), "custom-cp");
  mkdirSync(custom);
  writeFileSync(join(home, "config.json"), JSON.stringify({ gameRoots: { cyberpunk2077: custom } }));

  assert.equal(resolveGame("cyberpunk2077").root, custom);
});

test("resolveGame throws for an unknown domain, including inherited Object names", (t) => {
  sandbox(t);
  assert.throws(() => resolveGame("skyrim"), /unknown game "skyrim"/);
  assert.throws(() => resolveGame("constructor"), /unknown game "constructor"/);
});

test("resolveGame throws a clear error when the game is not installed", (t) => {
  sandbox(t);
  assert.throws(() => resolveGame("cyberpunk2077"), /Cyberpunk 2077 is not installed .*gameRoots\.cyberpunk2077/);
});

test("resolveGame throws when the configured gameRoots folder does not exist", (t) => {
  const { home } = sandbox(t);
  writeFileSync(join(home, "config.json"), JSON.stringify({ gameRoots: { cyberpunk2077: "/nonexistent/cp" } }));
  assert.throws(() => resolveGame("cyberpunk2077"), /is not installed/);
});
