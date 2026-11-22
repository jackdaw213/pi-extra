/**
 * cache-warm — overrides Pi's idle prompt-cache warming decision.
 *
 * Problem: Pi assumes a 15% chance that the operator returns within the cache
 * TTL while idle. With Opus prices that means no idle warming below ~96K prompt
 * tokens, so every pause longer than 5 minutes re-bills the whole prompt.
 *
 * This extension answers Pi's `cache_warming_decision` event:
 *   - "warm"  when the prompt has >= CACHE_WARM_MIN_TOKENS (default 20000) and
 *             the session was active recently enough (limits below).
 *   - "stop"  when the session is quiet longer than the limit.
 *   - no answer (keep Pi's decision) for small prompts or uncached models.
 *
 * Limits (minutes since the last session activity):
 *   - CACHE_WARM_IDLE_MIN (default 20): nothing runs.
 *   - CACHE_WARM_BUSY_MIN (default 60): an agent turn, a tool, or a background
 *     subagent runs.
 * Pi's hard limits still apply on top: 30 min after the last request while the
 * agent is settled, 60 min during a run. An extension cannot extend them.
 *
 * Optional: CACHE_WARM_LONG_RETENTION=1 sets PI_CACHE_RETENTION=long (1-hour
 * Anthropic cache, writes cost 2x input instead of 1.25x) unless already set.
 *
 * Log: one JSON line per decision and per lifecycle change in
 * ~/.cache/pi-cache-warm/<sessionId>.jsonl. CACHE_WARM_LOG=0 turns it off.
 */

import { appendFileSync, mkdirSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { decideCacheWarm, readConfig } from "./policy.ts";

const LOG_DIR = join(homedir(), ".cache", "pi-cache-warm");

export default function cacheWarm(pi: ExtensionAPI) {
	const cfg = readConfig(process.env);
	const logEnabled = process.env.CACHE_WARM_LOG !== "0";

	if (process.env.CACHE_WARM_LONG_RETENTION === "1" && !process.env.PI_CACHE_RETENTION) {
		process.env.PI_CACHE_RETENTION = "long";
	}

	let sessionId = "unknown";
	let lastActivityAt = Date.now();
	const runningTools = new Set<string>();
	const runningSubagents = new Set<string>();

	const touch = () => {
		lastActivityAt = Date.now();
	};

	const log = (record: Record<string, unknown>) => {
		if (!logEnabled) return;
		try {
			mkdirSync(LOG_DIR, { recursive: true });
			appendFileSync(
				join(LOG_DIR, `${sessionId}.jsonl`),
				`${JSON.stringify({ t: new Date().toISOString(), ...record })}\n`,
			);
		} catch {}
	};

	pi.on("session_start", (event, ctx) => {
		sessionId = ctx.sessionManager.getSessionId?.() ?? "unknown";
		runningTools.clear();
		runningSubagents.clear();
		touch();
		log({ ev: "session_start", reason: event.reason, cfg });
	});

	pi.on("input", () => touch());
	pi.on("agent_start", () => touch());
	pi.on("turn_end", () => touch());
	pi.on("agent_settled", (event) => {
		touch();
		log({ ev: "agent_settled", aborted: event.aborted, tools: runningTools.size, subagents: runningSubagents.size });
	});
	pi.on("tool_execution_start", (event) => {
		runningTools.add(event.toolCallId);
		touch();
	});
	pi.on("tool_execution_end", (event) => {
		runningTools.delete(event.toolCallId);
		touch();
	});

	const subagentStart = (data: unknown) => {
		const id = (data as { id?: string } | undefined)?.id;
		if (!id) return;
		runningSubagents.add(id);
		touch();
		log({ ev: "subagent_start", id, running: runningSubagents.size });
	};
	const subagentEnd = (data: unknown) => {
		const id = (data as { id?: string } | undefined)?.id;
		if (!id) return;
		runningSubagents.delete(id);
		touch();
		log({ ev: "subagent_end", id, running: runningSubagents.size });
	};
	pi.events.on("subagents:created", subagentStart);
	pi.events.on("subagents:started", subagentStart);
	pi.events.on("subagents:completed", subagentEnd);
	pi.events.on("subagents:failed", subagentEnd);

	pi.on("cache_warming_decision", (event, ctx) => {
		const agentRunning = !ctx.isIdle();
		const busy = agentRunning || runningTools.size > 0 || runningSubagents.size > 0;
		const verdict = decideCacheWarm(
			{
				now: Date.now(),
				lastActivityAt,
				busy,
				promptTokens: promptTokensFromWarmCost(event.warmCost, ctx),
				cacheable: ctx.model?.promptCache !== undefined,
			},
			cfg,
		);
		log({
			ev: "decision",
			pi: event.action,
			ours: verdict.action ?? "(pi)",
			reason: verdict.reason,
			agentRunning,
			tools: runningTools.size,
			subagents: runningSubagents.size,
			warmCost: round(event.warmCost),
			missCost: round(event.missCost),
		});
		return verdict.action ? { action: verdict.action } : undefined;
	});
}

/**
 * Pi prices a warm as cacheRead(promptTokens) + 1 output token, so the prompt
 * size follows from warmCost. Falls back to the context estimate.
 */
function promptTokensFromWarmCost(warmCost: number, ctx: ExtensionContext): number | null {
	const cost = ctx.model?.cost;
	if (cost && cost.cacheRead > 0 && warmCost > 0) {
		return Math.round(((warmCost - cost.output / 1e6) / cost.cacheRead) * 1e6);
	}
	return ctx.getContextUsage()?.tokens ?? null;
}

function round(v: number): number {
	return Math.round(v * 10_000) / 10_000;
}
