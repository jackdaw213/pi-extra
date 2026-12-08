import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";
import { GAMES } from "../lib/config.ts";
import { isProtected, normalizeRel, resolveTarget } from "../lib/safety.ts";

function fresh(t: TestContext): string {
  const dir = mkdtempSync("/tmp/pi-mods-test-");
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

const game = { ...GAMES.cyberpunk2077, root: "/unused" };

test("normalizeRel converts backslashes and drops ./ and empty segments", () => {
  assert.equal(normalizeRel("a\\b\\c.txt"), "a/b/c.txt");
  assert.equal(normalizeRel("./a//b/./c"), "a/b/c");
});

test("normalizeRel rejects escapes, absolute paths, drive letters and empty paths", () => {
  for (const bad of ["../x", "a/../../x", "/abs", "\\abs", "C:\\x", "C:/x", "", "./", "."]) {
    assert.throws(() => normalizeRel(bad), Error, `should reject ${JSON.stringify(bad)}`);
  }
});

test("resolveTarget returns the on-disk case of existing components", (t) => {
  const root = fresh(t);
  mkdirSync(join(root, "Archive", "PC", "Mod"), { recursive: true });
  assert.equal(resolveTarget(root, "archive/pc/mod/a.archive"), "Archive/PC/Mod/a.archive");
});

test("resolveTarget prefers an exact match over a case-insensitive one", (t) => {
  const root = fresh(t);
  mkdirSync(join(root, "Dir"), { recursive: true });
  mkdirSync(join(root, "dir"), { recursive: true });
  assert.equal(resolveTarget(root, "dir/x.txt"), "dir/x.txt");
  assert.equal(resolveTarget(root, "DIR/x.txt"), "Dir/x.txt");
});

test("resolveTarget keeps the names of components that do not exist yet", (t) => {
  const root = fresh(t);
  mkdirSync(join(root, "Archive"), { recursive: true });
  assert.equal(resolveTarget(root, "archive/new/deep/f.archive"), "Archive/new/deep/f.archive");
});

test("resolveTarget throws on a symlink on the way, even one pointing inside the root", (t) => {
  const root = fresh(t);
  const outside = fresh(t);
  mkdirSync(join(root, "real"), { recursive: true });
  symlinkSync(join(outside), join(root, "link"));
  symlinkSync(join(root, "real"), join(root, "inside"));
  assert.throws(() => resolveTarget(root, "link/a.archive"), /symlink/);
  assert.throws(() => resolveTarget(root, "inside/a.archive"), /symlink/);
});

test("resolveTarget throws on a symlinked file at the target", (t) => {
  const root = fresh(t);
  const outside = fresh(t);
  writeFileSync(join(outside, "victim.ini"), "x");
  mkdirSync(join(root, "bin", "x64"), { recursive: true });
  symlinkSync(join(outside, "victim.ini"), join(root, "bin", "x64", "dlssg_sm86.ini"));
  assert.throws(() => resolveTarget(root, "bin/x64/dlssg_sm86.ini"), /symlink/);
});

test("resolveTarget throws when a file is used as a directory", (t) => {
  const root = fresh(t);
  writeFileSync(join(root, "file.txt"), "x");
  assert.throws(() => resolveTarget(root, "file.txt/inner.txt"), /not a directory/);
});

test("resolveTarget throws on ../ and absolute input", (t) => {
  const root = fresh(t);
  assert.throws(() => resolveTarget(root, "../x"), /not allowed/);
  assert.throws(() => resolveTarget(root, "/etc/passwd"), /absolute/);
  assert.throws(() => resolveTarget(root, "C:\\x"), /absolute|drive|C:/);
});

test("isProtected: exact files, protected dirs and case-insensitive matches", () => {
  assert.equal(isProtected(game, "bin/x64/version.dll"), true);
  assert.equal(isProtected(game, "BIN\\X64\\Version.DLL"), true);
  assert.equal(isProtected(game, "bin/x64/dlssg_sm86/anything.bin"), true);
  assert.equal(isProtected(game, "bin/x64/dlssg_sm86.ini"), true);
  assert.equal(isProtected(game, "bin/x64/plugins/mod.asi"), false);
  assert.equal(isProtected(game, "bin/x64/dlssg_sm86_other.ini"), false);
  assert.equal(isProtected(game, "archive/pc/mod/a.archive"), false);
});
