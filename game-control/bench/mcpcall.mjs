// usage: node mcpcall.mjs '<json array of [tool, args]>'  ; "$W:<substr>" in window_id is replaced by the id of the first window whose title contains substr
import { spawn } from "node:child_process";
const p = spawn("/home/jackdaw/.cache/game-control/bin/computer-use-linux", ["mcp"], { stdio: ["pipe", "pipe", "inherit"] });
let buf = "", id = 0; const wait = {};
p.stdout.on("data", d => { buf += d; let i; while ((i = buf.indexOf("\n")) >= 0) { const l = buf.slice(0, i); buf = buf.slice(i + 1); try { const m = JSON.parse(l); if (wait[m.id]) wait[m.id](m); } catch {} } });
const call = (method, params) => new Promise(r => { const i = ++id; wait[i] = r; p.stdin.write(JSON.stringify({ jsonrpc: "2.0", id: i, method, params }) + "\n"); });
await call("initialize", { protocolVersion: "2025-06-18", capabilities: {}, clientInfo: { name: "t", version: "0" } });
p.stdin.write(JSON.stringify({ jsonrpc: "2.0", method: "notifications/initialized" }) + "\n");
const txt = r => (r.result?.content ?? []).filter(c => c.type === "text").map(c => c.text).join("\n");
for (const [name, args] of JSON.parse(process.argv[2])) {
  if (typeof args.window_id === "string" && args.window_id.startsWith("$W:")) {
    const w = JSON.parse(txt(await call("tools/call", { name: "list_windows", arguments: {} }))).windows.find(w => (w.title || "").includes(args.window_id.slice(3)));
    if (!w) { console.log(name, "no window", args.window_id); continue; }
    args.window_id = w.id ?? w.window_id;
  }
  const r = await call("tools/call", { name, arguments: args });
  const t = txt(r) || JSON.stringify(r.error);
  console.log("==", name, JSON.stringify(args), "\n", name === "list_windows" ? JSON.parse(t).windows.map(w => `${w.id ?? w.window_id} | ${w.app_id} | ${w.title}`).join("\n") : t.slice(0, +(process.env.LEN||300)));
}
p.kill(); process.exit(0);
