import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";
import { createExtension } from "../lib/extension.ts";

// Minimal stand-ins for pi's typebox Type and StringEnum: enough to check the declaration's shape.
const Type = {
  Object: (properties: unknown) => ({ type: "object", properties }),
  String: (o: unknown = {}) => ({ type: "string", ...(o as object) }),
  Number: (o: unknown = {}) => ({ type: "number", ...(o as object) }),
  Boolean: (o: unknown = {}) => ({ type: "boolean", ...(o as object) }),
  Array: (items: unknown, o: unknown = {}) => ({ type: "array", items, ...(o as object) }),
  Optional: (schema: object) => ({ ...schema, optional: true }),
};
const StringEnum = (values: string[], o: unknown = {}) => ({ type: "string", enum: values, ...(o as object) });

const ACTIONS = ["info", "search", "download", "plan", "install", "list", "undo", "update_check", "scan", "adopt", "dll_scan", "remove", "dlssg"];

function fakePi() {
  const tools: any[] = [];
  const handlers: Record<string, ((event: any, ctx: any) => any)[]> = {};
  const commands: Record<string, any> = {};
  const entries: { type: string; customType: string; data: unknown }[] = [];
  const sent: { text: string; options?: unknown }[] = [];
  let active = ["read", "bash"];
  return {
    tools,
    commands,
    entries,
    sent,
    sendUserMessage: (text: string, options?: unknown) => void sent.push({ text, options }),
    registerTool: (t: any) => void tools.push(t),
    registerCommand: (name: string, c: any) => void (commands[name] = c),
    on: (name: string, fn: (event: any, ctx: any) => any) => void (handlers[name] ??= []).push(fn),
    getActiveTools: () => [...active],
    setActiveTools: (names: string[]) => {
      active = [...names];
    },
    appendEntry: (customType: string, data: unknown) => void entries.push({ type: "custom", customType, data }),
    /** Runs every handler for `name` in order; returns the last result. */
    async emit(name: string, event: any, ctx: any) {
      let result: any;
      for (const fn of handlers[name] ?? []) result = await fn(event, ctx);
      return result;
    },
  };
}

type FakePi = ReturnType<typeof fakePi>;

function fakeCtx(over: { parent?: string; entries?: any[]; hasUI?: boolean; input?: string; idle?: boolean } = {}) {
  const notes: { text: string; level: string }[] = [];
  const confirms: string[] = [];
  return {
    hasUI: over.hasUI ?? true,
    isIdle: () => over.idle ?? true,
    notes,
    confirms,
    sessionManager: {
      getHeader: () => (over.parent ? { parentSession: over.parent } : {}),
      getEntries: () => over.entries ?? [],
    },
    ui: {
      confirm: async (title: string) => {
        confirms.push(title);
        return true;
      },
      input: async () => over.input,
      notify: (text: string, level: string) => void notes.push({ text, level }),
    },
  };
}

function setup(t: TestContext): { dir: string } {
  const dir = mkdtempSync("/tmp/pi-mods-test-");
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const saved = { PI_MODS_HOME: process.env.PI_MODS_HOME, PI_MODS_KEY_FILE: process.env.PI_MODS_KEY_FILE, PI_MODS_STEAM_ROOT: process.env.PI_MODS_STEAM_ROOT };
  process.env.PI_MODS_HOME = join(dir, "home");
  process.env.PI_MODS_KEY_FILE = join(dir, "secrets", "nexus-api-key");
  process.env.PI_MODS_STEAM_ROOT = join(dir, "steam");
  t.after(() => {
    for (const [k, v] of Object.entries(saved)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  });
  return { dir };
}

function loaded(t: TestContext): { pi: FakePi } {
  setup(t);
  const pi = fakePi();
  createExtension({ Type, StringEnum })(pi);
  return { pi };
}

test("registers one inactive tool named mods with a sequential mode and short prompt guidelines", (t) => {
  const { pi } = loaded(t);
  assert.equal(pi.tools.length, 1);
  const tool = pi.tools[0];
  assert.equal(tool.name, "mods");
  assert.equal(tool.defaultActive, false);
  assert.equal(tool.executionMode, "sequential");
  assert.equal(tool.promptSnippet, "Find, download, install, update and undo Nexus game mods");
  assert.ok(tool.promptGuidelines.length >= 3 && tool.promptGuidelines.length <= 4);
  for (const g of tool.promptGuidelines) assert.match(g, /\bmods\b/);
  assert.deepEqual(tool.parameters.properties.action.enum, ACTIONS);
  assert.equal(tool.parameters.properties.mod_id.type, "number");
  assert.equal(tool.parameters.properties.items.type, "array");
  assert.ok(tool.promptGuidelines.some((g: string) => g.includes("ONE mods download items=[{mod_id,file_id},...]")));
  assert.deepEqual(pi.getActiveTools(), ["read", "bash"], "registration alone does not activate");
});

test("automatic triggers are gone: no input or agent-start event activates the tool", async (t) => {
  const { pi } = loaded(t);
  const ctx = fakeCtx();
  for (const text of ["update all Cyberpunk mods", "https://www.nexusmods.com/cyberpunk2077/mods/42"]) {
    await pi.emit("input", { text, source: "interactive" }, ctx);
    await pi.emit("before_agent_start", {}, ctx);
  }
  assert.deepEqual(pi.getActiveTools(), ["read", "bash"]);
  assert.equal(pi.entries.length, 0);
  assert.equal(pi.sent.length, 0);
});

test("a child (subagent) session never re-activates the tool at session start", async (t) => {
  const { pi } = loaded(t);
  await pi.emit("session_start", {}, fakeCtx({ parent: "/x", entries: [{ type: "custom", customType: "pi-mods" }] }));
  assert.deepEqual(pi.getActiveTools(), ["read", "bash"]);
});

test("a resumed session with a pi-mods entry re-activates the tool at session start", async (t) => {
  const { pi } = loaded(t);
  await pi.emit("session_start", {}, fakeCtx({ entries: [{ type: "custom", customType: "other" }] }));
  assert.deepEqual(pi.getActiveTools(), ["read", "bash"]);
  await pi.emit("session_start", {}, fakeCtx({ entries: [{ type: "custom", customType: "pi-mods", data: { active: true } }] }));
  assert.deepEqual(pi.getActiveTools(), ["read", "bash", "mods"]);
});

test("/mods activates the tool, records it, and shows a status line without the key", async (t) => {
  const { pi } = loaded(t);
  const ctx = fakeCtx();
  await pi.commands.mods.handler("", ctx);
  assert.deepEqual(pi.getActiveTools(), ["read", "bash", "mods"]);
  assert.deepEqual(pi.entries, [{ type: "custom", customType: "pi-mods", data: { active: true } }]);
  assert.equal(ctx.notes.length, 1);
  assert.equal(ctx.notes[0].level, "info");
  assert.match(ctx.notes[0].text, /Nexus API key: no/);
  assert.match(ctx.notes[0].text, /nxm handler:/);
  assert.match(ctx.notes[0].text, /- cyberpunk2077: /);
});

test("/mods <text> activates, then sends the text as a user message", async (t) => {
  const { pi } = loaded(t);
  const order: string[] = [];
  pi.setActiveTools = ((orig) => (names: string[]) => {
    order.push("activate");
    orig(names);
  })(pi.setActiveTools);
  pi.sendUserMessage = ((orig) => (text: string, options?: unknown) => {
    order.push("send");
    orig(text, options);
  })(pi.sendUserMessage);
  await pi.commands.mods.handler("hello there", fakeCtx());
  assert.deepEqual(pi.getActiveTools(), ["read", "bash", "mods"]);
  assert.deepEqual(pi.sent, [{ text: "hello there", options: undefined }]);
  assert.deepEqual(order, ["activate", "send"]);
});

test("/mods <text> while the agent is busy queues the text as a follow-up", async (t) => {
  const { pi } = loaded(t);
  await pi.commands.mods.handler("update all Cyberpunk mods", fakeCtx({ idle: false }));
  assert.deepEqual(pi.getActiveTools(), ["read", "bash", "mods"]);
  assert.deepEqual(pi.sent, [{ text: "update all Cyberpunk mods", options: { deliverAs: "followUp" } }]);
});

test("/mods with no text activates and sends nothing", async (t) => {
  const { pi } = loaded(t);
  const ctx = fakeCtx();
  await pi.commands.mods.handler("  ", ctx);
  assert.deepEqual(pi.getActiveTools(), ["read", "bash", "mods"]);
  assert.equal(pi.sent.length, 0);
  assert.equal(ctx.notes.length, 1);
});

test("/mods key writes the key file with mode 600 and never echoes the key", async (t) => {
  const { pi } = loaded(t);
  const ctx = fakeCtx({ input: "  test-key-123  " });
  await pi.commands.mods.handler("key", ctx);
  const file = process.env.PI_MODS_KEY_FILE as string;
  assert.equal(readFileSync(file, "utf8"), "test-key-123\n");
  assert.equal(statSync(file).mode & 0o777, 0o600);
  assert.equal(ctx.notes.length, 1);
  assert.doesNotMatch(ctx.notes[0].text, /test-key-123/);
  assert.deepEqual(pi.getActiveTools(), ["read", "bash"], "/mods key does not activate the tool");
});

test("/mods key with an empty answer writes nothing", async (t) => {
  const { pi } = loaded(t);
  const ctx = fakeCtx({ input: "   " });
  await pi.commands.mods.handler("key", ctx);
  assert.equal(existsSync(process.env.PI_MODS_KEY_FILE as string), false);
  assert.equal(ctx.notes[0].level, "warning");
});
