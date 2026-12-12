// Preload for the computer-use-linux REPL worker: `node --import repl-channel-preload.mjs`.
// Written into the node wrapper by index.ts. It must never throw: a failed import would
// stop the worker, and then every desktop_script call fails. So the whole install is guarded,
// the channel module included.
import vm from "node:vm";

try {
  const { installChannel } = await import("./repl-channel.mjs");
  installChannel(vm);
} catch {
  // No channel: the prelude notes "takeover pause unavailable" and runs the script without a pause.
}
