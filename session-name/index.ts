/**
 * session-autoname — automatically names new sessions.
 *
 * When the FIRST real user message of a session arrives (typed in the terminal, or sent over RPC
 * by the KDE agent; non-empty, not a slash command) and the session has no name yet, generate a
 * short title (3-6 words, <=48 chars) from the prompt via a cheap nested model call, then
 * set it as the session name. Input from an extension (sendUserMessage) is not named.
 * The KDE agent puts the operator's memory in front of each question ("Operator says: <question>"):
 * the title is made from the question only.
 *
 * Strictly fire-and-forget: the naming call never delays or blocks the run.
 * Every failure is silent; if the model reply is unusable the title falls back
 * to the first words of the prompt. At most one naming attempt per session;
 * re-armed by `session_start` (so /new starts naming again). A session that
 * already has a name (/name, --name, resume) is skipped for good.
 */

import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import type { Model } from "@earendil-works/pi-ai";

const TITLE_SYSTEM_PROMPT =
	"Reply with ONLY a 3-6 word title summarizing this conversation start. No quotes, no punctuation at the end.";
const TITLE_MAX_CHARS = 48;
const TITLE_MAX_TOKENS = 32;
const TITLE_TIMEOUT_MS = 10_000;
const PROMPT_EXCERPT_CHARS = 500;
const FALLBACK_WORD_COUNT = 5;
/** localllm server "strata" on 127.0.0.1:8081 (pi-localllm-provider slugs the server name into the provider id). */
const PREFERRED_PROVIDER = "strata";
const PREFERRED_MODEL_ID = "local";
const LAST_RESORT_TITLE = "New session";
/** Input sources that name a session: typed ("interactive") and RPC clients such as the KDE agent ("rpc"). */
const NAMED_SOURCES: ReadonlySet<string> = new Set(["interactive", "rpc"]);
/** Where the KDE agent's question starts after its memory block (kde-agent/agent/memory.py). */
const QUESTION_MARKER = "Operator says: ";
/**
 * Strata thinks by default: at maxTokens 32 the whole budget goes to reasoning
 * and the reply is empty. Strata turns thinking off on reasoning_effort "none",
 * but pi sends no reasoning_effort for "off". So the title call asks for
 * "minimal" on a model copy whose thinkingLevelMap sends "none" for it.
 */
const TITLE_REASONING = "minimal" as const;
const NO_THINKING_EFFORT = "none";

/**
 * The title model: strata/local, else the session model. None when the session
 * itself runs on strata: the server holds one conversation (PARALLEL=1), so a
 * title call would evict the session's KV cache. The prompt words name it then.
 */
function resolveTitleModel(ctx: ExtensionContext): Model<any> | undefined {
	if ((ctx.model as { provider?: string } | undefined)?.provider === PREFERRED_PROVIDER) return undefined;
	try {
		const registry = ctx.modelRegistry as { find?(provider: string, modelId: string): unknown } | undefined;
		const direct = registry?.find?.(PREFERRED_PROVIDER, PREFERRED_MODEL_ID) as Model<any> | undefined;
		if (direct) {
			return {
				...direct,
				thinkingLevelMap: { ...direct.thinkingLevelMap, [TITLE_REASONING]: NO_THINKING_EFFORT },
			} as Model<any>;
		}
	} catch {
		// registry in an odd state — fall through to the session model
	}
	return ctx.model;
}

/** The operator's own words: the text after the KDE agent's memory block, else the whole text. */
function questionOf(text: string): string {
	const at = text.lastIndexOf(QUESTION_MARKER);
	return (at >= 0 ? text.slice(at + QUESTION_MARKER.length) : text).trim();
}

/** Strip quotes/backticks, collapse whitespace, drop trailing punctuation, cap length. */
function sanitizeTitle(raw: string | undefined): string | undefined {
	if (!raw) return undefined;
	let title = raw
		.replace(/[`"']/g, "")
		.replace(/\s+/g, " ")
		.trim()
		.replace(/[.!,;:?—–-]+$/u, "")
		.trim();
	if (!title || !/\p{L}/u.test(title)) return undefined;
	if (title.length <= TITLE_MAX_CHARS) return title;
	const cut = title.slice(0, TITLE_MAX_CHARS);
	const lastSpace = cut.lastIndexOf(" ");
	title = (lastSpace > 0 ? cut.slice(0, lastSpace) : cut).trim();
	return title || undefined;
}

/** Last-resort title: the first words of the prompt itself. */
function fallbackTitle(excerpt: string): string {
	const words = excerpt
		.replace(/\s+/g, " ")
		.trim()
		.split(" ")
		.filter(Boolean)
		.slice(0, FALLBACK_WORD_COUNT)
		.join(" ");
	return sanitizeTitle(words) ?? LAST_RESORT_TITLE;
}

function abortSignalAfter(ms: number): AbortSignal {
	if (typeof AbortSignal.timeout === "function") return AbortSignal.timeout(ms);
	const controller = new AbortController();
	const timer = setTimeout(() => controller.abort(), ms);
	if (typeof timer === "object" && timer !== null && "unref" in timer) (timer as { unref(): void }).unref();
	return controller.signal;
}

/** Generate the title and set it. Never throws; never notifies. */
async function nameSession(promptText: string, ctx: ExtensionContext, setName: (title: string) => void): Promise<void> {
	try {
		const excerpt = promptText.slice(0, PROMPT_EXCERPT_CHARS);
		let replyText = "";
		const model = resolveTitleModel(ctx);
		if (model) {
			try {
				const stream = ctx.modelRegistry.streamSimple(
					model,
					{
						systemPrompt: TITLE_SYSTEM_PROMPT,
						messages: [
							{ role: "user", content: [{ type: "text", text: excerpt }], timestamp: Date.now() },
						],
					},
					{ maxTokens: TITLE_MAX_TOKENS, signal: abortSignalAfter(TITLE_TIMEOUT_MS), reasoning: TITLE_REASONING },
				);
				const reply = await stream.result();
				replyText = (reply?.content ?? [])
					.filter((part): part is { type: "text"; text: string } => part.type === "text")
					.map((part) => part.text)
					.join(" ");
			} catch {
				// model call failed or timed out — fall back to prompt words below
			}
		}
		// Re-check: the user may have named the session while the call was in flight.
		if (replyText) {
			const fromModel = sanitizeTitle(replyText);
			if (fromModel) {
				setName(fromModel);
				return;
			}
		}
		setName(fallbackTitle(excerpt));
	} catch {
		// naming is best-effort — fail silently
	}
}

export default function sessionAutoname(pi: ExtensionAPI) {
	// One naming attempt per session; re-armed on every session start (/new, resume, fork).
	let armed = true;

	pi.on("session_start", () => {
		try {
			armed = true;
		} catch {
			// ignore
		}
	});

	pi.on("input", (event, ctx) => {
		try {
			if (!NAMED_SOURCES.has(event.source)) return undefined;
			const text = questionOf(event.text ?? "");
			if (!text || text.startsWith("/")) return undefined;
			if (!armed) return undefined;
			armed = false; // consume the single attempt, even if naming fails below
			if (pi.getSessionName() !== undefined) return undefined; // already named: skip for good
			void nameSession(text, ctx, (title) => {
				try {
					if (pi.getSessionName() === undefined) pi.setSessionName(title);
				} catch {
					// ignore
				}
			});
		} catch {
			// never let naming affect input handling
		}
		return undefined;
	});
}
