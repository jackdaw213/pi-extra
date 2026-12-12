// The pill bridge's rules (index.ts pillEnabled). A terminal Pi session has no pill by default, so it
// drives nothing on the island and takes no pill-events.sock over. GAME_CONTROL_PILL=on turns it on for
// that session. In KDE agent mode (GAME_CONTROL_AGENT=1) the extension starts no bridge, because the
// agent daemon owns pill-events.sock.
import { test, describe } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";

register("./hooks.mjs", import.meta.url);
const { agentMode, pillEnabled } = await import("../index.ts");
const { islandWanted } = await import("../pill.ts");

const OVERLAY = "/opt/gc/overlay/overlay-indicator";

describe("KDE agent mode", () => {
	test("GAME_CONTROL_AGENT=1 is the agent; other values are not", () => {
		assert.equal(agentMode({ GAME_CONTROL_AGENT: "1" }), true);
		assert.equal(agentMode({ GAME_CONTROL_AGENT: "0" }), false);
		assert.equal(agentMode({ GAME_CONTROL_AGENT: "yes" }), false);
		assert.equal(agentMode({}), false);
	});

	test("in the agent the extension starts no pill bridge, even with GAME_CONTROL_PILL=on", () => {
		assert.equal(pillEnabled({ GAME_CONTROL_AGENT: "1" }, OVERLAY), false);
		assert.equal(pillEnabled({ GAME_CONTROL_AGENT: "1", GAME_CONTROL_PILL: "on" }, OVERLAY), false);
	});

	test("no overlay, no pill, in either mode", () => {
		assert.equal(pillEnabled({}, null), false);
		assert.equal(pillEnabled({ GAME_CONTROL_AGENT: "1" }, null), false);
		assert.equal(pillEnabled({ GAME_CONTROL_PILL: "on" }, null), false);
	});
});

describe("terminal Pi: the pill is off by default", () => {
	test("a terminal session with the overlay on starts no pill bridge", () => {
		assert.equal(pillEnabled({}, OVERLAY), false);
	});

	test("only the word on turns it on in a terminal session", () => {
		assert.equal(pillEnabled({ GAME_CONTROL_PILL: "on" }, OVERLAY), true);
		assert.equal(pillEnabled({ GAME_CONTROL_PILL: "" }, OVERLAY), false);
		assert.equal(pillEnabled({ GAME_CONTROL_PILL: "1" }, OVERLAY), false);
		assert.equal(pillEnabled({ GAME_CONTROL_PILL: "off" }, OVERLAY), false);
		assert.equal(pillEnabled({ GAME_CONTROL_PILL: "ON" }, OVERLAY), false);
	});

	test("the takeover countdown follows the same rule: the agent, or the terminal with GAME_CONTROL_PILL=on", () => {
		assert.equal(islandWanted({}), false);
		assert.equal(islandWanted({ GAME_CONTROL_PILL: "on" }), true);
		assert.equal(islandWanted({ GAME_CONTROL_AGENT: "1" }), true);
	});
});
