// KDE agent mode (GAME_CONTROL_AGENT=1): the extension starts no pill bridge, because the agent
// daemon owns pill-events.sock (game-control/agent). Terminal Pi keeps its pill.
import { test, describe } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";

register("./hooks.mjs", import.meta.url);
const { agentMode, pillEnabled } = await import("../index.ts");

const OVERLAY = "/opt/gc/overlay/overlay-indicator";

describe("KDE agent mode", () => {
	test("GAME_CONTROL_AGENT=1 is the agent; other values are not", () => {
		assert.equal(agentMode({ GAME_CONTROL_AGENT: "1" }), true);
		assert.equal(agentMode({ GAME_CONTROL_AGENT: "0" }), false);
		assert.equal(agentMode({ GAME_CONTROL_AGENT: "yes" }), false);
		assert.equal(agentMode({}), false);
	});

	test("in the agent the extension starts no pill bridge, even with the overlay on", () => {
		assert.equal(pillEnabled({ GAME_CONTROL_AGENT: "1" }, OVERLAY), false);
	});

	test("terminal Pi keeps its pill when the overlay is on", () => {
		assert.equal(pillEnabled({}, OVERLAY), true);
	});

	test("no overlay, no pill, in either mode", () => {
		assert.equal(pillEnabled({}, null), false);
		assert.equal(pillEnabled({ GAME_CONTROL_AGENT: "1" }, null), false);
	});
});
