// The pill bridge's rules (index.ts pillEnabled). A terminal Pi session has no pill by default, so it
// drives nothing on the island and takes no pill-events.sock over. KDE_AGENT_PILL=on turns it on for
// that session. In KDE agent mode (KDE_AGENT_MODE=1) the extension starts no bridge, because the
// agent daemon owns pill-events.sock.
import { test, describe } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";

register("./hooks.mjs", import.meta.url);
const { agentMode, pillEnabled } = await import("../index.ts");
const { islandWanted } = await import("../pill.ts");

const OVERLAY = "/opt/gc/overlay/overlay-indicator";

describe("KDE agent mode", () => {
	test("KDE_AGENT_MODE=1 is the agent; other values are not", () => {
		assert.equal(agentMode({ KDE_AGENT_MODE: "1" }), true);
		assert.equal(agentMode({ KDE_AGENT_MODE: "0" }), false);
		assert.equal(agentMode({ KDE_AGENT_MODE: "yes" }), false);
		assert.equal(agentMode({}), false);
	});

	test("in the agent the extension starts no pill bridge, even with KDE_AGENT_PILL=on", () => {
		assert.equal(pillEnabled({ KDE_AGENT_MODE: "1" }, OVERLAY), false);
		assert.equal(pillEnabled({ KDE_AGENT_MODE: "1", KDE_AGENT_PILL: "on" }, OVERLAY), false);
	});

	test("no overlay, no pill, in either mode", () => {
		assert.equal(pillEnabled({}, null), false);
		assert.equal(pillEnabled({ KDE_AGENT_MODE: "1" }, null), false);
		assert.equal(pillEnabled({ KDE_AGENT_PILL: "on" }, null), false);
	});
});

describe("terminal Pi: the pill is off by default", () => {
	test("a terminal session with the overlay on starts no pill bridge", () => {
		assert.equal(pillEnabled({}, OVERLAY), false);
	});

	test("only the word on turns it on in a terminal session", () => {
		assert.equal(pillEnabled({ KDE_AGENT_PILL: "on" }, OVERLAY), true);
		assert.equal(pillEnabled({ KDE_AGENT_PILL: "" }, OVERLAY), false);
		assert.equal(pillEnabled({ KDE_AGENT_PILL: "1" }, OVERLAY), false);
		assert.equal(pillEnabled({ KDE_AGENT_PILL: "off" }, OVERLAY), false);
		assert.equal(pillEnabled({ KDE_AGENT_PILL: "ON" }, OVERLAY), false);
	});

	test("the takeover countdown follows the same rule: the agent, or the terminal with KDE_AGENT_PILL=on", () => {
		assert.equal(islandWanted({}), false);
		assert.equal(islandWanted({ KDE_AGENT_PILL: "on" }), true);
		assert.equal(islandWanted({ KDE_AGENT_MODE: "1" }), true);
	});
});
