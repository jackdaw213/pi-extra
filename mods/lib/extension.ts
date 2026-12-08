// pi wiring for the mods tool: registration, activation rules, the /mods command and the execute bridge.
// Takes pi's Type and StringEnum as dependencies so tests can run it without pi installed.
import { execFileSync, spawn } from "node:child_process";
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { dirname } from "node:path";
import { runAction } from "./actions.ts";
import type { Deps, Params } from "./actions.ts";
import { GAMES, apiKeyFile, readApiKey, statePaths } from "./config.ts";
import { loadManifests } from "./manifest.ts";
import { Nexus } from "./nexus.ts";
import { resolveGame } from "./steam.ts";

const NAME = "mods";
const ENTRY = "pi-mods";
const ACTIONS = [
  "info",
  "search",
  "download",
  "plan",
  "install",
  "list",
  "undo",
  "update_check",
  "scan",
  "adopt",
  "dll_scan",
  "remove",
  "dlssg",
];

const GUIDELINES = [
  "Use mods for Nexus mod work (search, info, download, plan, install, undo). Never copy or delete files in a game folder with bash or write.",
  "mods flow: download (shows the archive tree) → plan (omit mappings for FOMOD or game-layout archives, else pass {from,to}) → show the plan to the operator → install (the operator confirms in a dialog).",
  "To update: mods update_check, then ONE mods download items=[{mod_id,file_id},...] with ALL outdated mods (its Next line; Nexus pages open together), then plan + install per mod. Mods without a manifest: mods scan, match groups with mods search, confirm each match with the operator, then mods adopt.",
  "DLL mods and DLSS frame generation: mods dll_scan, then mods dlssg. Propose removal of conflicting or obsolete DLL mods (e.g. DLSS Enabler, OptiScaler, dlssg-to-fsr3 next to dlssg_sm86) and remove them with mods remove only after the operator agrees.",
];

function run(cmd: string, args: string[]): Promise<void> {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { stdio: "ignore" });
    child.on("error", reject);
    child.on("close", (code) => (code === 0 ? resolve() : reject(new Error(`${cmd} exited ${code}`))));
  });
}

/** Opens the Nexus page through the desktop portal; xdg-open when the portal is not there. */
async function openUrl(url: string): Promise<void> {
  try {
    await run("busctl", [
      "--user",
      "call",
      "org.freedesktop.portal.Desktop",
      "/org/freedesktop/portal/desktop",
      "org.freedesktop.portal.OpenURI",
      "OpenURI",
      "ssa{sv}",
      "",
      url,
      "0",
    ]);
  } catch {
    await run("xdg-open", [url]);
  }
}

function nxmHandler(): string {
  try {
    const out = execFileSync("xdg-mime", ["query", "default", "x-scheme-handler/nxm"], {
      encoding: "utf8",
      stdio: ["ignore", "pipe", "ignore"],
    });
    return out.trim() || "none";
  } catch {
    return "unknown (xdg-mime not available)";
  }
}

function statusText(): string {
  const games = Object.keys(GAMES).map((g) => {
    let root: string;
    try {
      root = resolveGame(g).root;
    } catch {
      root = "not found";
    }
    return `- ${g}: ${root}, ${loadManifests(g).length} manifests`;
  });
  return [
    `Nexus API key: ${readApiKey() ? "yes" : "no"}`,
    `nxm handler: ${nxmHandler()}`,
    "games:",
    ...games,
  ].join("\n");
}

export function createExtension(deps: { Type: any; StringEnum: any }): (pi: any) => void {
  const { Type, StringEnum } = deps;

  const parameters = Type.Object({
    action: StringEnum(ACTIONS, { description: "What to do" }),
    game: Type.Optional(Type.String({ description: "Nexus game domain, e.g. cyberpunk2077" })),
    url: Type.Optional(Type.String({ description: "nexusmods.com mod URL or nxm:// link" })),
    mod_id: Type.Optional(Type.Number({ description: "Nexus mod id" })),
    file_id: Type.Optional(Type.Number({ description: "Nexus file id" })),
    query: Type.Optional(Type.String({ description: "search text" })),
    archive_path: Type.Optional(Type.String({ description: "local archive file, instead of a Nexus download" })),
    archive: Type.Optional(Type.String({ description: "archive file name from download" })),
    name: Type.Optional(Type.String({ description: "mod name" })),
    mappings: Type.Optional(
      Type.Array(Type.Object({ from: Type.String(), to: Type.String() }), {
        description: "archive path -> game path; omit for FOMOD or game-layout archives",
      }),
    ),
    replaces: Type.Optional(Type.String({ description: "installed mod id to update" })),
    keep: Type.Optional(Type.Array(Type.String(), { description: "old-version files to leave in place" })),
    plan_id: Type.Optional(Type.String({ description: "plan id from plan" })),
    id: Type.Optional(Type.String({ description: "installed mod id" })),
    paths: Type.Optional(Type.Array(Type.String(), { description: "game-relative files or dirs (adopt, remove)" })),
    version: Type.Optional(Type.String({ description: "mod version" })),
    allow_conflicts: Type.Optional(Type.Boolean({ description: "install over files owned by other mods" })),
    force: Type.Optional(Type.Boolean({ description: "undo even when files were modified" })),
    timeout_s: Type.Optional(Type.Number({ description: "nxm link wait in seconds (default 300; a batch adds 60 s per extra item)" })),
    items: Type.Optional(
      Type.Array(
        Type.Object({
          url: Type.Optional(Type.String({ description: "nexusmods.com mod URL or nxm:// link" })),
          mod_id: Type.Optional(Type.Number({ description: "Nexus mod id" })),
          file_id: Type.Optional(Type.Number({ description: "Nexus file id" })),
        }),
        { description: "download several mods at once: Nexus pages open together" },
      ),
    ),
  });

  return function (pi: any): void {
    const isChild = (ctx: any): boolean => !!ctx?.sessionManager?.getHeader?.()?.parentSession;

    // Records the activation in the session so a resumed session re-activates it.
    const activate = (record: boolean): void => {
      const active: string[] = pi.getActiveTools();
      if (active.includes(NAME)) return;
      pi.setActiveTools([...active, NAME]);
      if (record) pi.appendEntry(ENTRY, { active: true });
    };

    const depsFor = (ctx: any, signal: AbortSignal | undefined, onUpdate: any): Deps => {
      const key = readApiKey();
      return {
        nexus: new Nexus(key),
        hasKey: key !== undefined,
        paths: statePaths(),
        resolveGame,
        confirm: ctx.hasUI ? (t, m) => ctx.ui.confirm(t, m) : () => undefined,
        openUrl,
        signal,
        progress: (text) => onUpdate?.({ content: [{ type: "text", text }], details: {} }),
        now: () => Date.now(),
      };
    };

    pi.registerTool({
      name: NAME,
      label: "Nexus mods",
      description:
        "Nexus game mods: search, info, download, plan, install, undo, list, update_check, scan, adopt; " +
        "DLL and DLSS frame-gen checks: dll_scan, dlssg; removal of unowned files: remove (plan, then install).",
      promptSnippet: "Find, download, install, update and undo Nexus game mods",
      promptGuidelines: GUIDELINES,
      parameters,
      defaultActive: false,
      executionMode: "sequential",
      async execute(_toolCallId: string, params: Params, signal: AbortSignal, onUpdate: any, ctx: any) {
        const text = await runAction(params, depsFor(ctx, signal, onUpdate));
        return { content: [{ type: "text", text }], details: {} };
      },
    });

    pi.on("session_start", async (_event: any, ctx: any) => {
      if (isChild(ctx)) return;
      const entries: any[] = ctx.sessionManager?.getEntries?.() ?? [];
      if (entries.some((e) => e.type === "custom" && e.customType === ENTRY)) activate(false);
    });

    pi.registerCommand(NAME, {
      description: "Nexus mods: /mods shows status and activates the tool; /mods <text> activates it and sends text as the request; /mods key saves the Nexus API key",
      handler: async (args: string, ctx: any) => {
        const text = args.trim();
        if (text === "key") return saveKey(ctx);
        activate(true);
        if (text) {
          if (ctx.isIdle()) pi.sendUserMessage(text);
          else pi.sendUserMessage(text, { deliverAs: "followUp" });
          return;
        }
        if (ctx.hasUI) ctx.ui.notify(statusText(), "info");
      },
    });
  };
}

/** /mods key: the key goes straight to the key file (mode 600). It is never echoed. */
async function saveKey(ctx: any): Promise<void> {
  if (!ctx.hasUI) return;
  const typed = await ctx.ui.input("Nexus API key", "paste the key from nexusmods.com (API tab)");
  const key = typed?.trim();
  if (!key) {
    ctx.ui.notify("no key entered", "warning");
    return;
  }
  const file = apiKeyFile();
  mkdirSync(dirname(file), { recursive: true, mode: 0o700 });
  writeFileSync(file, `${key}\n`, { mode: 0o600 });
  chmodSync(file, 0o600);
  ctx.ui.notify(`Nexus API key saved to ${file}`, "info");
}
