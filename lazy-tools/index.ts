// lazy-tools: keep rarely used tools out of the declared tool list (saves prompt tokens) without ever
// changing the list mid-conversation (keeps the prompt cache valid). Hidden tools stay active and callable
// through `codemode`. A skill's group is unhidden for the rest of the session when its SKILL.md is read or
// `/skill:<name>` is typed. Disable with LAZY_TOOLS=off.
import { Type } from "typebox";

const HIDDEN = [
  "find_roots", "observe_ui", "search_ui", "expand_ui", "inspect_ui", "act_ui", "read_text", "wait_for",
  "launch_browser", "navigate_browser", "evaluate_browser", // pi-computer-use
  "quiz", "learn_ask_user_question", "visual_explainer", "matt_pocock_workflow", "review_loop",
  "deep_search", "web_extract", "research_checkpoint",
];
// skill name (SKILL.md parent dir) -> tools to unhide
const SKILL_TOOLS: Record<string, string[]> = {
  teach: ["quiz", "learn_ask_user_question"],
  "pi-deep-research": ["deep_search", "web_extract", "research_checkpoint"],
  "visual-explainer": ["visual_explainer"],
};
const CARRIER = "lazy_tools_loadout"; // inert tool; only exists to run prepareLoadout (codemode's hook can't be extended)

export default function (pi: any) {
  if (process.env.LAZY_TOOLS === "off") return;
  const shown = new Set<string>();
  const hidden = () => HIDDEN.filter((n) => !shown.has(n));

  pi.registerTool({
    name: CARRIER,
    label: "Lazy tools",
    description: "internal",
    parameters: Type.Object({}),
    exposure: "model-only", // declared (so its hook runs) but not callable from codemode; hides itself below
    // Hide only when codemode is active, else the hidden tools would be unreachable (e.g. subagents without it).
    prepareLoadout: (l: any) => ({
      hiddenDeclarations: l.declared.some((t: any) => t.name === "codemode") ? [...hidden(), CARRIER] : [CARRIER],
    }),
    async execute() {
      return { content: [{ type: "text", text: "" }], details: {} };
    },
  });

  // Awareness: the model can't see hidden declarations, so name them in one line. The line is static for the
  // whole session (not trimmed on unhide) so it never changes the system prompt a second time.
  // Subagent children in "append" prompt mode inherit this line, so it is phrased conditionally.
  const line = `Rarely used tools; if you have codemode, call them via it as tools.NAME(args): ${HIDDEN.join(", ")}.`;
  pi.on("before_agent_start", async (event: any) => {
    const active = pi.getActiveTools();
    if (!active.includes("codemode") || !active.includes(CARRIER)) return; // nothing is hidden otherwise
    const o = event.systemPromptOptions;
    o.appendSystemPrompt = [o.appendSystemPrompt, line].filter(Boolean).join("\n\n");
  });

  const unhide = (skill: string) => {
    const add = (SKILL_TOOLS[skill] ?? []).filter((n) => !shown.has(n));
    if (!add.length) return;
    add.forEach((n) => shown.add(n));
    pi.setActiveTools([...new Set([...pi.getActiveTools(), ...add])]); // re-runs prepareLoadout
  };
  pi.on("tool_call", async (event: any) => {
    if (event.toolName !== "read") return;
    const m = String(event.input?.path ?? "").match(/\/([^/]+)\/SKILL\.md$/);
    if (m) unhide(m[1]);
  });
  pi.on("input", async (event: any) => {
    const m = String(event.text ?? "").match(/^\/skill:(\S+)/);
    if (m) unhide(m[1]);
    return { action: "continue" };
  });
}
