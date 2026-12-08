import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { peVersionInfo } from "../lib/pe.ts";

const u16 = (s: string) => Buffer.from(s + "\0", "utf16le");

/** A synthetic VS_VERSION_INFO block: each key is followed by 0x00 padding to 4 bytes, then its value. */
function versionBlock(strings: Record<string, string>): Buffer {
  const parts: Buffer[] = [Buffer.alloc(64, 0x11), u16("VS_VERSION_INFO")];
  for (const [key, value] of Object.entries(strings)) {
    parts.push(u16(key));
    let len = parts.reduce((n, b) => n + b.length, 0);
    while (len % 4 !== 0) {
      parts.push(Buffer.alloc(1));
      len++;
    }
    parts.push(u16(value));
  }
  return Buffer.concat(parts);
}

test("reads the five StringFileInfo fields from a synthetic version block", () => {
  const buf = versionBlock({
    CompanyName: "ThirteenAG",
    FileDescription: "Ultimate ASI Loader",
    ProductName: "Ultimate-ASI-Loader-x64",
    FileVersion: "6.0.0",
    OriginalFilename: "version.dll",
  });
  assert.deepEqual(peVersionInfo(buf), {
    company: "ThirteenAG",
    description: "Ultimate ASI Loader",
    product: "Ultimate-ASI-Loader-x64",
    version: "6.0.0",
    original: "version.dll",
  });
});

test("returns only the fields that are present and non-empty", () => {
  const buf = versionBlock({ ProductName: "DLSS Enabler", FileVersion: "1.60.00", CompanyName: "   " });
  assert.deepEqual(peVersionInfo(buf), { product: "DLSS Enabler", version: "1.60.00" });
});

test("a file without a VS_VERSION_INFO block has no version info", () => {
  const buf = Buffer.concat([Buffer.from("MZ"), u16("ProductName"), u16("Not a version block")]);
  assert.deepEqual(peVersionInfo(buf), {});
});

test("keys before the VS_VERSION_INFO block are ignored", () => {
  const buf = Buffer.concat([u16("CompanyName"), u16("Decoy"), versionBlock({ FileDescription: "Real" })]);
  assert.deepEqual(peVersionInfo(buf), { description: "Real" });
});

test("reads the real Cyberpunk DLLs when they are installed (skipped otherwise)", (t) => {
  const bin = join(homedir(), ".local", "share", "Steam", "steamapps", "common", "Cyberpunk 2077", "bin", "x64");
  const asi = join(bin, "version.dll");
  const dlss = join(bin, "dxgi.dll");
  if (!existsSync(asi) || !existsSync(dlss)) return t.skip("Cyberpunk 2077 not installed here");
  const info = peVersionInfo(readFileSync(asi));
  assert.equal(info.company, "ThirteenAG");
  assert.equal(info.description, "Ultimate ASI Loader");
  assert.equal(info.version, "6.0.0");
  assert.equal(peVersionInfo(readFileSync(dlss)).product, "DLSS Enabler");
  assert.equal(peVersionInfo(readFileSync(dlss)).version, "1.60.00");
});
