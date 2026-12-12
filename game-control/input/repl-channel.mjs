// Channel for the takeover pause, for the computer-use-linux REPL worker.
//
// The REPL worker has no require, no process, no fs and no net, so the desktop_script
// prelude cannot reach the takeover watcher (input/takeover.py) by itself. The node
// wrapper (index.ts writes it as ~/.cache/game-control/bin/node-repl) starts the worker
// with `--import input/repl-channel-preload.mjs`, which adds one global, __gcChannel,
// to every vm context the worker creates. The prelude takes it and deletes the global,
// so user code never sees it. The channel has three functions and nothing else:
//
//   span(begin, end)   append one injection span to the journal (sync; never throws)
//   paused()           true while the manual pause flag exists (sync; never throws)
//   query(request)     ask the watcher; resolves to its JSON reply, or rejects (async)
//
// The paths below follow input/takeover.py's Paths class: change them there too.

import fs from "node:fs";
import net from "node:net";

export const DEFAULT_STATE_DIR = "/tmp/game-control";
export const QUERY_TIMEOUT_MS = 1000;
const INSTALLED = Symbol.for("game-control.takeover-channel");

/** The channel for one state directory. Paths follow input/takeover.py's Paths. */
export function makeChannel({ stateDir = DEFAULT_STATE_DIR } = {}) {
  const journal = `${stateDir}/takeover.journal`;
  const socketPath = `${stateDir}/takeover.sock`;
  const pauseFlag = `${stateDir}/pause`;
  return Object.freeze({
    span(begin, end) {
      try {
        const line = JSON.stringify({ k: "span", b: Number(begin), e: Number(end), by: "repl" }) + "\n";
        fs.appendFileSync(journal, line, { mode: 0o600 });
        return true;
      } catch {
        return false;
      }
    },
    paused() {
      try {
        return fs.existsSync(pauseFlag);
      } catch {
        return false;
      }
    },
    query(request) {
      return new Promise((resolve, reject) => {
        let settled = false;
        let buf = "";
        const sock = net.createConnection({ path: socketPath });
        const finish = (error, value) => {
          if (settled) return;
          settled = true;
          sock.destroy();
          if (error) reject(error);
          else resolve(value);
        };
        sock.setEncoding("utf8");
        sock.setTimeout(QUERY_TIMEOUT_MS, () => finish(new Error("the takeover watcher did not answer in time")));
        sock.on("connect", () => sock.write(JSON.stringify(request) + "\n"));
        sock.on("data", (chunk) => {
          buf += chunk;
          const end = buf.indexOf("\n");
          if (end < 0) return;
          let value;
          try {
            value = JSON.parse(buf.slice(0, end));
          } catch {
            finish(new Error("the takeover watcher sent a bad reply"));
            return;
          }
          finish(null, value);
        });
        sock.on("error", (err) => finish(new Error(`the takeover watcher is not reachable (${err.code || err.message})`)));
        sock.on("close", () => finish(new Error("the takeover watcher closed the connection")));
      });
    },
  });
}

/**
 * Patch vm.createContext so every new context gets __gcChannel (non-enumerable,
 * configurable, so the prelude can delete it). Idempotent. `vmModule` is the
 * object `require("node:vm")` returns (its default export when imported).
 */
export function installChannel(vmModule, options = {}) {
  if (vmModule.createContext[INSTALLED]) return;
  const original = vmModule.createContext;
  const channel = makeChannel(options);
  const patched = function createContext(sandbox, ...rest) {
    if (sandbox && typeof sandbox === "object" && !Object.prototype.hasOwnProperty.call(sandbox, "__gcChannel")) {
      Object.defineProperty(sandbox, "__gcChannel", { value: channel, configurable: true, enumerable: false, writable: false });
    }
    return original.call(vmModule, sandbox, ...rest);
  };
  patched[INSTALLED] = true;
  vmModule.createContext = patched;
}
