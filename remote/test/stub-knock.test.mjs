// Seam: stub/stub.mjs — the cold-start knock gate (ADR 0009). Each knock here
// must be REFUSED. An accepted knock would run systemd-run, so no test in this
// file ever sends a knock the stub would accept. Each stub instance exits
// after one request (docs/SPEC.md §11), so every test starts its own.
import { test, after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { cp, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createServer } from "node:net";
import { fileURLToPath } from "node:url";
import { signKnock } from "../shared/knock.mjs";

const repo = join(fileURLToPath(new URL(".", import.meta.url)), "..");
const TOKEN = "machine-token-for-stub-tests";
const NOW = Date.now();
const dirs = [];
const children = [];

after(async () => {
  for (const c of children) c.kill("SIGKILL");
  for (const d of dirs) await rm(d, { recursive: true, force: true });
});

async function workdir() {
  const dir = await mkdtemp(join(tmpdir(), "pi-remote-stub-test-"));
  dirs.push(dir);
  return dir;
}

async function writeConfig(dir, token = TOKEN) {
  const cfg = join(dir, "config.json");
  await writeFile(cfg, JSON.stringify({ hubUrl: "ws://127.0.0.1:1/agent", machineToken: token, machineId: "m" }));
  return cfg;
}

function freePort() {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.listen(0, "127.0.0.1", () => {
      const port = srv.address().port;
      srv.close(() => resolve(port));
    });
    srv.on("error", reject);
  });
}

// Starts a stub from `stubPath` and resolves once it prints its listen line.
async function startStub(stubPath, configPath, port) {
  const child = spawn(process.execPath, [stubPath], {
    env: { ...process.env, PI_REMOTE_CONFIG: configPath, PI_REMOTE_STUB_PORT: String(port) },
    stdio: ["ignore", "pipe", "pipe"],
  });
  children.push(child);
  const log = { text: "" };
  child.stdout.on("data", (d) => (log.text += String(d)));
  child.stderr.on("data", (d) => (log.text += String(d)));
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`stub did not listen: ${log.text}`)), 5000);
    const check = () => {
      if (log.text.includes("listening")) {
        clearTimeout(timer);
        resolve();
      }
    };
    child.stdout.on("data", check);
    child.once("exit", () => {
      clearTimeout(timer);
      reject(new Error(`stub exited early: ${log.text}`));
    });
  });
  return { child, log };
}

// Sends one knock to a fresh stub; returns the status, body and stub log.
async function knockOnce(stubPath, query, { token = TOKEN } = {}) {
  const dir = await workdir();
  const port = await freePort();
  const { child, log } = await startStub(stubPath, await writeConfig(dir, token), port);
  const exited = once(child, "exit");
  const res = await fetch(`http://127.0.0.1:${port}/spawn?${query}`);
  const body = await res.json();
  await Promise.race([
    exited,
    new Promise((_, reject) => setTimeout(() => reject(new Error("stub did not exit after one request")), 5000).unref()),
  ]);
  return { status: res.status, body, log: log.text };
}

const repoStub = join(repo, "stub", "stub.mjs");

test("the raw machine token in the query is refused", async () => {
  const r = await knockOnce(repoStub, new URLSearchParams({ token: TOKEN, name: "x", kind: "temp" }).toString());
  assert.equal(r.status, 401);
  assert.deepEqual(r.body, { ok: false, error: "bad knock" });
  assert.match(r.log, /knock refused: missing signature/);
});

test("a knock signed with another token is refused", async () => {
  const fields = signKnock({ token: "some-other-token", name: "x", kind: "temp", now: NOW });
  const r = await knockOnce(repoStub, new URLSearchParams(fields).toString());
  assert.equal(r.status, 401);
  assert.match(r.log, /knock refused: bad signature/);
});

test("a knock with an old timestamp is refused", async () => {
  const fields = signKnock({ token: TOKEN, name: "x", kind: "temp", now: NOW - 120_000 });
  const r = await knockOnce(repoStub, new URLSearchParams(fields).toString());
  assert.equal(r.status, 401);
  assert.match(r.log, /outside the allowed window/);
});

test("a knock whose name was changed after signing is refused", async () => {
  const fields = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  const r = await knockOnce(repoStub, new URLSearchParams({ ...fields, name: "evil" }).toString());
  assert.equal(r.status, 401);
  assert.match(r.log, /knock refused: bad signature/);
});

test("a knock whose kind was changed after signing is refused", async () => {
  const fields = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  const r = await knockOnce(repoStub, new URLSearchParams({ ...fields, kind: "normal" }).toString());
  assert.equal(r.status, 401);
});

test("a knock without a signature is refused", async () => {
  const { sig: _dropped, ...unsigned } = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  const r = await knockOnce(repoStub, new URLSearchParams(unsigned).toString());
  assert.equal(r.status, 401);
  assert.match(r.log, /missing signature/);
});

test("an installed layout (./shared/ next to stub.mjs) loads the verifier and refuses a raw token", async () => {
  // Same copy install.sh makes: stub.mjs and shared/ side by side.
  const install = await workdir();
  await cp(join(repo, "stub", "stub.mjs"), join(install, "stub.mjs"));
  await cp(join(repo, "shared"), join(install, "shared"), { recursive: true });
  const r = await knockOnce(join(install, "stub.mjs"), new URLSearchParams({ token: TOKEN }).toString());
  assert.equal(r.status, 401);
  assert.match(r.log, /knock refused: missing signature/);
});
