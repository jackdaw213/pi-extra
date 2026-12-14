// Seam: the hub's cold-start knock on the wire (ADR 0009). A real hub process
// knocks a FAKE stub (a plain HTTP server in this test that only records the
// request and never spawns anything). The test checks that the knock carries
// signed fields only — never the machine token — and that the stub-side
// verifier accepts it with the machine token.
//
// Throwaway env only (conventions.md): random ports, /tmp state, test password.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer as createHttpServer } from "node:http";
import { createServer as createNetServer } from "node:net";
import { mkdtemp, writeFile, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import WebSocket from "../hub/node_modules/ws/index.js";
import { verifyKnock } from "../shared/knock.mjs";

const hubRoot = join(fileURLToPath(new URL(".", import.meta.url)), "..", "hub");
const PASSWORD = "test-pw";
const MACHINE_ID = "knock-hub-machine";
const TOKEN = "knock-hub-token-0123456789abcdef";

let workdir = null;
let tokensFile = null;
let machinesFile = null;
let hub = null;
let stub = null;

// Port for a child process: probe a free port, then release it for the child.
function freePort() {
  return new Promise((resolve, reject) => {
    const probe = createNetServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const port = probe.address().port;
      probe.close(() => resolve(port));
    });
  });
}

// Port for a fake server that stays in this process.
function listen(server) {
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => resolve(server.address().port));
  });
}

async function waitForHub(port, tries = 100) {
  for (let n = tries; n > 0; n--) {
    try {
      const res = await fetch(`http://127.0.0.1:${port}/api/health`);
      if (res.ok) return;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 100));
  }
  throw new Error("hub did not come up");
}

function startHub(port, extraEnv = {}) {
  const child = spawn(process.execPath, [join(hubRoot, "server.mjs")], {
    cwd: hubRoot,
    env: {
      ...process.env,
      PI_REMOTE_PORT: String(port),
      PI_REMOTE_PASSWORD: PASSWORD,
      PI_REMOTE_TOKENS_FILE: tokensFile,
      PI_REMOTE_MACHINES_FILE: machinesFile,
      ...extraEnv,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  child.stderr.on("data", (d) => process.stderr.write(`[hub] ${d}`));
  return child;
}

// One agent says hello so the hub records the machine (addresses + spawn token).
async function registerMachineOnce(port) {
  const ws = new WebSocket(`ws://127.0.0.1:${port}/agent`);
  const welcomed = new Promise((resolve, reject) => {
    ws.once("error", reject);
    ws.on("message", (data) => {
      if (JSON.parse(String(data)).type === "welcome") resolve();
    });
  });
  await new Promise((resolve, reject) => {
    ws.once("open", resolve);
    ws.once("error", reject);
  });
  ws.send(
    JSON.stringify({
      v: 1,
      type: "hello",
      machine: { id: MACHINE_ID, hostname: "knock-host", os: "linux", release: "", addresses: ["127.0.0.1"] },
      session: {
        id: "sess-knock",
        name: "sess-knock",
        cwd: "/tmp",
        model: null,
        thinkingLevel: null,
        state: "idle",
        pid: 4343,
        mode: "remote",
        kind: "temp",
        startedAt: new Date().toISOString(),
      },
      token: TOKEN,
    })
  );
  await welcomed;
  ws.close();
  // The record is written right after register; give the write a beat.
  await new Promise((r) => setTimeout(r, 250));
}

before(async () => {
  workdir = await mkdtemp(join(tmpdir(), "pi-remote-knock-hub-test-"));
  tokensFile = join(workdir, "tokens");
  machinesFile = join(workdir, "machines.json");
  await writeFile(tokensFile, `${TOKEN}\n`);
});

after(async () => {
  if (hub) hub.kill("SIGKILL");
  if (stub) stub.close();
  if (workdir) await rm(workdir, { recursive: true, force: true });
});

test("a cold-start knock carries signed fields and never the machine token", async () => {
  // Boot 1: the machine says hello; its record (addresses, spawn token) is saved.
  const firstPort = await freePort();
  hub = startHub(firstPort);
  await waitForHub(firstPort);
  await registerMachineOnce(firstPort);
  const saved = JSON.parse(await readFile(machinesFile, "utf8"));
  assert.ok(saved.some((m) => m.machine?.id === MACHINE_ID), "machine record saved");
  hub.kill("SIGKILL");
  hub = null;

  // The fake stub records the first knock it receives.
  const knocks = [];
  let onKnock;
  const knocked = new Promise((resolve) => (onKnock = resolve));
  stub = createHttpServer((req, res) => {
    knocks.push(req.url);
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok: true }));
    onKnock(req.url);
  });
  const stubPort = await listen(stub);

  // Boot 2: no agent is connected, so the hub must knock the stub (SPEC §6 path 2).
  const port = await freePort();
  hub = startHub(port, { PI_REMOTE_STUB_PORT: String(stubPort) });
  await waitForHub(port);
  const cookie = await login(port);
  const res = await fetch(`http://127.0.0.1:${port}/api/spawn`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Cookie: cookie },
    body: JSON.stringify({ machineId: MACHINE_ID, name: "from the phone", kind: "normal" }),
  });
  assert.equal(res.status, 202);

  const knockUrl = await Promise.race([
    knocked,
    new Promise((_, reject) =>
      setTimeout(() => reject(new Error("hub did not knock the stub within 5 s")), 5000).unref()
    ),
  ]);
  const url = new URL(knockUrl, "http://127.0.0.1");
  assert.equal(url.pathname, "/spawn");
  assert.deepEqual([...url.searchParams.keys()].sort(), ["kind", "name", "nonce", "sig", "ts"]);
  assert.ok(!knockUrl.includes(TOKEN), "the machine token must not appear in the knock");
  assert.equal(knocks.length, 1);

  const verdict = verifyKnock({ token: TOKEN, params: url.searchParams });
  assert.deepEqual(verdict, { ok: true, name: "from the phone", kind: "normal" });
});

async function login(port) {
  const res = await fetch(`http://127.0.0.1:${port}/api/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: PASSWORD }),
  });
  assert.equal(res.status, 204);
  const c = /pr_auth=[^;]+/.exec(res.headers.get("set-cookie") || "")?.[0];
  assert.ok(c, "login must set pr_auth cookie");
  return c;
}
