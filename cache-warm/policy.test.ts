import { test } from "node:test";
import assert from "node:assert/strict";
import { decideCacheWarm, readConfig } from "./policy.ts";

const MIN = 60_000;
const cfg = readConfig({});
const base = { now: 100 * MIN, lastActivityAt: 100 * MIN, busy: false, promptTokens: 71_000, cacheable: true };

test("defaults", () => {
	assert.deepEqual(cfg, { minTokens: 20_000, idleLimitMs: 20 * MIN, busyLimitMs: 60 * MIN });
});

test("env overrides; bad values keep defaults", () => {
	const c = readConfig({ CACHE_WARM_MIN_TOKENS: "5000", CACHE_WARM_IDLE_MIN: "10", CACHE_WARM_BUSY_MIN: "x" });
	assert.deepEqual(c, { minTokens: 5000, idleLimitMs: 10 * MIN, busyLimitMs: 60 * MIN });
});

test("idle 5 min, 71K prompt -> warm (Pi says stop here)", () => {
	assert.equal(decideCacheWarm({ ...base, lastActivityAt: base.now - 5 * MIN }, cfg).action, "warm");
});

test("idle past idle limit -> stop", () => {
	assert.equal(decideCacheWarm({ ...base, lastActivityAt: base.now - 21 * MIN }, cfg).action, "stop");
});

test("busy (subagent) past idle limit but within busy limit -> warm", () => {
	assert.equal(decideCacheWarm({ ...base, busy: true, lastActivityAt: base.now - 45 * MIN }, cfg).action, "warm");
});

test("busy past busy limit -> stop", () => {
	assert.equal(decideCacheWarm({ ...base, busy: true, lastActivityAt: base.now - 61 * MIN }, cfg).action, "stop");
});

test("small prompt -> keep Pi decision", () => {
	assert.equal(decideCacheWarm({ ...base, promptTokens: 10_000 }, cfg).action, undefined);
});

test("unknown size or uncached model -> keep Pi decision", () => {
	assert.equal(decideCacheWarm({ ...base, promptTokens: null }, cfg).action, undefined);
	assert.equal(decideCacheWarm({ ...base, cacheable: false }, cfg).action, undefined);
});

test("limit applies even to small prompts", () => {
	assert.equal(decideCacheWarm({ ...base, promptTokens: 1000, lastActivityAt: base.now - 30 * MIN }, cfg).action, "stop");
});
