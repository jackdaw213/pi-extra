// Seam: the hub's peer allow-list at the network boundary (ADR 0009). Boots a
// REAL hub process twice with throwaway env (conventions.md): once with the list
// set to 10.9.9.9 (the test's 127.0.0.1 peer is refused over HTTP and over a
// WebSocket upgrade) and once with 127.0.0.1 (the same peer is accepted).
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { connect, createServer as createNetServer } from "node:net";
import { mkdtemp, writeFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import WebSocket from "../hub/node_modules/ws/index.js";

const hubRoot = join(fileURLToPath(new URL(".", import.meta.url)), "..", "hub");
const PASSWORD = "test-pw";
const TOKEN = "peers-boundary-token";
const READY = "pi-remote hub listening on port";

let workdir = null;
const children = [];

before(async () => {
  workdir = await mkdtemp(join(tmpdir(), "pi-remote-peers-test-"));
  await writeFile(join(workdir, "tokens"), `${TOKEN}\n`);
});

after(async () => {
  for (const c of children) c.kill("SIGKILL");
  if (workdir) await rm(workdir, { recursive: true, force: true });
});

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

// Boots the hub with the given allow-list and resolves once it logs ready.
async function bootHub(allowedPeers) {
  const port = await freePort();
  const child = spawn(process.execPath, [join(hubRoot, "server.mjs")], {
    cwd: hubRoot,
    env: {
      ...process.env,
      PI_REMOTE_PORT: String(port),
      PI_REMOTE_PASSWORD: PASSWORD,
      PI_REMOTE_TOKENS_FILE: join(workdir, "tokens"),
      PI_REMOTE_MACHINES_FILE: join(workdir, `machines-${port}.json`),
      PI_REMOTE_ALLOWED_PEERS: allowedPeers,
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  children.push(child);
  let out = "";
  child.stdout.on("data", (d) => (out += String(d)));
  child.stderr.on("data", (d) => (out += String(d)));
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`hub did not start: ${out}`)), 10_000);
    child.stdout.on("data", () => {
      if (out.includes(READY)) {
        clearTimeout(timer);
        resolve();
      }
    });
    child.once("exit", () => {
      clearTimeout(timer);
      reject(new Error(`hub exited early: ${out}`));
    });
  });
  return { port, child, output: () => out };
}

// Sends a WebSocket upgrade request by hand and returns every byte the hub sent
// before it closed the socket.
function rawUpgrade(port) {
  return new Promise((resolve, reject) => {
    const sock = connect(port, "127.0.0.1");
    let data = "";
    sock.on("connect", () => {
      sock.write(
        `GET /agent HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nUpgrade: websocket\r\n` +
          "Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
      );
    });
    sock.on("data", (d) => (data += String(d)));
    sock.on("close", () => resolve(data));
    sock.on("error", reject);
  });
}

test("a peer outside the list is refused over HTTP and over a WebSocket upgrade", async () => {
  const hub = await bootHub("10.9.9.9");
  const http = await fetch(`http://127.0.0.1:${hub.port}/api/health`);
  assert.equal(http.status, 403);
  assert.equal(http.headers.get("content-type"), "application/json; charset=utf-8");
  assert.deepEqual(await http.json(), { error: "Forbidden." });

  const page = await fetch(`http://127.0.0.1:${hub.port}/`);
  assert.equal(page.status, 403, "static files are refused too");

  assert.equal(await rawUpgrade(hub.port), "HTTP/1.1 403 Forbidden\r\n\r\n");

  const ws = new WebSocket(`ws://127.0.0.1:${hub.port}/agent`);
  const failed = await once(ws, "error").then(([e]) => e).catch((e) => e);
  assert.ok(failed instanceof Error, "a WebSocket client must not open");

  assert.match(hub.output(), /Refused connection from 127\.0\.0\.1/);
  assert.match(hub.output(), /Peer allow-list \(PI_REMOTE_ALLOWED_PEERS\): 10\.9\.9\.9/);
});

test("a peer on the list is accepted over HTTP and over a WebSocket upgrade", async () => {
  const hub = await bootHub("127.0.0.1");
  const res = await fetch(`http://127.0.0.1:${hub.port}/api/health`);
  assert.equal(res.status, 200);
  assert.deepEqual(await res.json(), { ok: true });

  const ws = new WebSocket(`ws://127.0.0.1:${hub.port}/agent`);
  await once(ws, "open");
  ws.close();
  assert.match(hub.output(), /Peer allow-list \(PI_REMOTE_ALLOWED_PEERS\): 127\.0\.0\.1/);
});

test("an invalid allow-list stops the hub at start with a message", async () => {
  const port = await freePort();
  const child = spawn(process.execPath, [join(hubRoot, "server.mjs")], {
    cwd: hubRoot,
    env: {
      ...process.env,
      PI_REMOTE_PORT: String(port),
      PI_REMOTE_PASSWORD: PASSWORD,
      PI_REMOTE_TOKENS_FILE: join(workdir, "tokens"),
      PI_REMOTE_MACHINES_FILE: join(workdir, `machines-${port}.json`),
      PI_REMOTE_ALLOWED_PEERS: "10.9.9.0/24",
    },
    stdio: ["ignore", "pipe", "pipe"],
  });
  children.push(child);
  let err = "";
  child.stderr.on("data", (d) => (err += String(d)));
  const [code] = await once(child, "exit");
  assert.notEqual(code, 0);
  assert.match(err, /PI_REMOTE_ALLOWED_PEERS: "10\.9\.9\.0\/24" is not an exact IP address/);
});
