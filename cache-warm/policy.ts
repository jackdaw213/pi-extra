/**
 * Pure decision logic for the cache-warm extension. No pi imports, so
 * `node --test policy.test.ts` can test it directly.
 */

export interface CacheWarmConfig {
	/** Force a warm only when the prompt has at least this many tokens. */
	minTokens: number;
	/** Nothing runs (no agent turn, tool, or subagent): warm for this long after the last activity. */
	idleLimitMs: number;
	/** Agent turn, tool, or background subagent runs: warm for this long after the last activity. */
	busyLimitMs: number;
}

export interface CacheWarmState {
	now: number;
	/** Time of the last session activity: request, tool end, subagent start/end, agent settle. */
	lastActivityAt: number;
	/** True while the agent runs, a tool runs, or a background subagent runs. */
	busy: boolean;
	/** Prompt tokens of the request that the warm replays. null = unknown. */
	promptTokens: number | null;
	/** True when the model declares a cache lifetime (Pi only asks then, but check anyway). */
	cacheable: boolean;
}

export type CacheWarmAction = "warm" | "stop" | undefined;

export interface CacheWarmVerdict {
	/** undefined = keep Pi's own decision. */
	action: CacheWarmAction;
	reason: string;
}

export function decideCacheWarm(state: CacheWarmState, cfg: CacheWarmConfig): CacheWarmVerdict {
	const quietMs = Math.max(0, state.now - state.lastActivityAt);
	const limitMs = state.busy ? cfg.busyLimitMs : cfg.idleLimitMs;
	if (quietMs > limitMs) {
		return { action: "stop", reason: `${state.busy ? "busy" : "idle"} limit ${fmtMin(limitMs)} passed (${fmtMin(quietMs)})` };
	}
	if (!state.cacheable) return { action: undefined, reason: "model has no cache lifetime" };
	if (state.promptTokens === null) return { action: undefined, reason: "prompt size unknown" };
	if (state.promptTokens < cfg.minTokens) {
		return { action: undefined, reason: `prompt ${state.promptTokens} < ${cfg.minTokens} tokens` };
	}
	return { action: "warm", reason: `${state.busy ? "busy" : "idle"} ${fmtMin(quietMs)} <= ${fmtMin(limitMs)}` };
}

function fmtMin(ms: number): string {
	return `${(ms / 60_000).toFixed(1)}m`;
}

/** Read config from env vars, with defaults. Values are minutes / tokens. */
export function readConfig(env: Record<string, string | undefined>): CacheWarmConfig {
	const num = (key: string, dflt: number) => {
		const v = Number(env[key]);
		return Number.isFinite(v) && v >= 0 ? v : dflt;
	};
	return {
		minTokens: num("CACHE_WARM_MIN_TOKENS", 20_000),
		idleLimitMs: num("CACHE_WARM_IDLE_MIN", 20) * 60_000,
		busyLimitMs: num("CACHE_WARM_BUSY_MIN", 60) * 60_000,
	};
}
