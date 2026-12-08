import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, symlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";
import { extractArchive } from "../lib/archive.ts";

function fresh(t: TestContext): string {
  const dir = mkdtempSync("/tmp/pi-mods-test-");
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

// Create an archive of `dir/<name>` with the 7z binary.
function make7z(cwd: string, switches: string[], archive: string, name: string): void {
  execFileSync("7z", ["a", ...switches, archive, name], { cwd, stdio: "pipe" });
}

// Relative paths of every regular file under root (Linux separators).
function listFiles(root: string): string[] {
  return (readdirSync(root, { recursive: true }) as string[])
    .filter((p) => statSync(join(root, p)).isFile())
    .sort();
}

function writeMod(dir: string): void {
  mkdirSync(join(dir, "mod", "sub dir", "deep"), { recursive: true });
  mkdirSync(join(dir, "mod", "bin", "x64"), { recursive: true });
  writeFileSync(join(dir, "mod", "a.txt"), "top\n");
  writeFileSync(join(dir, "mod", "sub dir", "deep", "file name.txt"), "nested\n");
  writeFileSync(join(dir, "mod", "bin", "x64", "plugin.dll"), Buffer.from([0x4d, 0x5a, 0x00, 0x01]));
}

const EXPECTED = ["mod/a.txt", "mod/bin/x64/plugin.dll", "mod/sub dir/deep/file name.txt"];

test("extracts a zip with nested dirs and a file name with spaces", async (t) => {
  const dir = fresh(t);
  writeMod(dir);
  make7z(dir, ["-tzip"], "mod.zip", "mod");

  const dest = join(dir, "out");
  await extractArchive(join(dir, "mod.zip"), dest);

  assert.deepEqual(listFiles(dest), EXPECTED);
  assert.equal(readFileSync(join(dest, "mod", "sub dir", "deep", "file name.txt"), "utf8"), "nested\n");
  assert.deepEqual(readFileSync(join(dest, "mod", "bin", "x64", "plugin.dll")), Buffer.from([0x4d, 0x5a, 0x00, 0x01]));
});

test("extracts a 7z archive the same way", async (t) => {
  const dir = fresh(t);
  writeMod(dir);
  make7z(dir, ["-t7z"], "mod.7z", "mod");

  const dest = join(dir, "out");
  await extractArchive(join(dir, "mod.7z"), dest);

  assert.deepEqual(listFiles(dest), EXPECTED);
});

test("replaces a stale dest", async (t) => {
  const dir = fresh(t);
  writeMod(dir);
  make7z(dir, ["-tzip"], "mod.zip", "mod");
  const dest = join(dir, "out");
  mkdirSync(dest);
  writeFileSync(join(dest, "stale.txt"), "old");

  await extractArchive(join(dir, "mod.zip"), dest);

  assert.deepEqual(listFiles(dest), EXPECTED);
});

test("refuses an archive that contains a symlink and leaves no dest behind", async (t) => {
  const dir = fresh(t);
  mkdirSync(join(dir, "mod"));
  writeFileSync(join(dir, "mod", "a.txt"), "x");
  symlinkSync("a.txt", join(dir, "mod", "link"));
  make7z(dir, ["-snl", "-tzip"], "links.zip", "mod");

  const dest = join(dir, "out");
  await assert.rejects(extractArchive(join(dir, "links.zip"), dest), /archive contains a symlink: mod\/link/);
  assert.equal(existsSync(dest), false);
});

test("throws with 7z's message for a file that is not an archive", async (t) => {
  const dir = fresh(t);
  writeFileSync(join(dir, "broken.zip"), "this is not a zip file");

  const dest = join(dir, "out");
  await assert.rejects(extractArchive(join(dir, "broken.zip"), dest), /7z exited with 2: .*ERROR/s);
  assert.equal(existsSync(dest), false);
});

test("refuses a zip with a ../ entry before extracting anything", async (t) => {
  const dir = fresh(t);
  const zip = join(dir, "evil.zip");
  execFileSync("python3", ["-c", `import zipfile\nz=zipfile.ZipFile(${JSON.stringify(zip)},"w")\nz.writestr("ok.txt","ok")\nz.writestr("../evil.txt","x")\nz.close()`]);
  const dest = join(dir, "out", "dest");
  await assert.rejects(extractArchive(zip, dest), /escapes the extraction dir: \.\.\/evil\.txt/);
  assert.equal(existsSync(dest), false);
  assert.equal(existsSync(join(dir, "out", "evil.txt")), false);
});
