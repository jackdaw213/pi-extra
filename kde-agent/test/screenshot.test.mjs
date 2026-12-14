// The screenshot tool (screenshot.ts): the socket protocol against a fake daemon on a real UNIX socket, the reply's
// text and image, the errors as text, the registration in index.ts, the label on the island. No desktop, no daemon,
// no picture is taken.
import { test, describe, after } from "node:test";
import assert from "node:assert/strict";
import { register } from "node:module";
import { createServer } from "node:net";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

register("./hooks.mjs", import.meta.url);
// index.ts loads the takeover watch and the overlay unless these are off (as desktop-script.test.mjs does).
process.env.KDE_AGENT_TAKEOVER = "off";
process.env.KDE_AGENT_OVERLAY = "off";
const PILL_DIR = mkdtempSync(join(tmpdir(), "gc-shot-pill-"));
process.env.KDE_AGENT_PILL_DIR = PILL_DIR;
process.env.KDE_AGENT_STATE_DIR = PILL_DIR;

const shot = await import("../screenshot.ts");
const { default: extension } = await import("../index.ts");
const pill = await import("../pill.ts");
const { Type } = await import("./typebox-stub.mjs");

const { agentSocketPath, askAgent, screenshotText, shotMode, takeScreenshot, registerScreenshot, SCREENSHOT_TOOL } = shot;

// A tiny folder for the sockets: UNIX socket paths are short.
const DIR = mkdtempSync(join(tmpdir(), "gc-shot-"));
after(() => {
	rmSync(DIR, { recursive: true, force: true });
	rmSync(PILL_DIR, { recursive: true, force: true });
});

/** A fake daemon: each request line goes to `respond(request, socket)`. `seen` keeps the requests. */
async function fakeDaemon(name, respond) {
	const path = join(DIR, name);
	const seen = [];
	const server = createServer((socket) => {
		let buf = "";
		socket.setEncoding("utf8");
		socket.on("error", () => {});
		socket.on("data", (chunk) => {
			buf += chunk;
			const end = buf.indexOf("\n");
			if (end < 0) return;
			const request = JSON.parse(buf.slice(0, end));
			seen.push(request);
			respond(request, socket);
		});
	});
	await new Promise((resolve) => server.listen(path, resolve));
	return {
		path,
		seen,
		close: () => new Promise((resolve) => server.close(() => resolve())),
	};
}

const PRESS_REPLY = { ok: true, source: "press", age_s: 2.6, mode: "monitor", mime: "image/jpeg", data: "QUJD", width: 64, height: 32 };

function fakePi() {
	const tools = [];
	const handlers = new Map();
	return {
		tools,
		handlers,
		registerTool(tool) {
			tools.push(tool);
		},
		on(name, fn) {
			handlers.set(name, [...(handlers.get(name) ?? []), fn]);
		},
	};
}

describe("the socket of the daemon", () => {
	test("KDE_AGENT_SOCKET is the socket when the daemon sets it", () => {
		assert.equal(agentSocketPath({ KDE_AGENT_SOCKET: "/run/x/agent.sock", KDE_AGENT_PILL_DIR: "/other" }), "/run/x/agent.sock");
	});

	test("without it, agent.sock is in the pill directory, else in /tmp/kde-agent", () => {
		assert.equal(agentSocketPath({ KDE_AGENT_PILL_DIR: "/pills" }), "/pills/agent.sock");
		assert.equal(agentSocketPath({}), "/tmp/kde-agent/agent.sock");
		assert.equal(agentSocketPath({ KDE_AGENT_SOCKET: "  " }), "/tmp/kde-agent/agent.sock", "a blank value is not a path");
	});
});

describe("the mode", () => {
	test("monitor is the monitor; anything else is the window (the default)", () => {
		assert.equal(shotMode("monitor"), "monitor");
		assert.equal(shotMode("window"), "window");
		assert.equal(shotMode(undefined), "window");
		assert.equal(shotMode("region"), "window");
	});
});

describe("the text of a reply", () => {
	test("a key press's picture says its age and mode", () => {
		assert.equal(screenshotText({ source: "press", age_s: 2.6, mode: "monitor" }, "window"), "Screenshot from the key press, 3 s old (monitor).");
		assert.equal(screenshotText({ source: "press", age_s: 0, mode: "monitor" }, "window"), "Screenshot from the key press, 0 s old (monitor).");
	});

	test("a new picture says its mode", () => {
		assert.equal(screenshotText({ source: "new", age_s: 0, mode: "window" }, "window"), "New screenshot (window).");
		assert.equal(screenshotText({ source: "new" }, "monitor"), "New screenshot (monitor).");
	});
});

describe("askAgent: one JSON line each way", () => {
	test("the request goes out as one line and the reply comes back as an object", async () => {
		const daemon = await fakeDaemon("one.sock", (request, socket) => socket.end(`${JSON.stringify({ ok: true, echo: request.mode })}\n`));
		try {
			const reply = await askAgent(daemon.path, { cmd: "screenshot", mode: "monitor" }, 5000);
			assert.deepEqual(daemon.seen, [{ cmd: "screenshot", mode: "monitor" }]);
			assert.deepEqual(reply, { ok: true, echo: "monitor" });
		} finally {
			await daemon.close();
		}
	});

	test("a reply that comes in pieces is read whole", async () => {
		const daemon = await fakeDaemon("pieces.sock", (request, socket) => {
			const line = `${JSON.stringify(PRESS_REPLY)}\n`;
			socket.write(line.slice(0, 40));
			setTimeout(() => socket.end(line.slice(40)), 50);
		});
		try {
			assert.deepEqual(await askAgent(daemon.path, { cmd: "screenshot" }, 5000), PRESS_REPLY);
		} finally {
			await daemon.close();
		}
	});

	test("no daemon is an error that says the agent is not running", async () => {
		await assert.rejects(askAgent(join(DIR, "missing.sock"), { cmd: "screenshot" }, 5000), /the KDE agent is not running/);
	});

	test("a connection closed without a reply is an error", async () => {
		const daemon = await fakeDaemon("closed.sock", (request, socket) => socket.end());
		try {
			await assert.rejects(askAgent(daemon.path, { cmd: "screenshot" }, 5000), /closed the connection without a reply/);
		} finally {
			await daemon.close();
		}
	});

	test("a reply that is not JSON is an error", async () => {
		const daemon = await fakeDaemon("junk.sock", (request, socket) => socket.end("not json\n"));
		try {
			await assert.rejects(askAgent(daemon.path, { cmd: "screenshot" }, 5000), /not JSON/);
		} finally {
			await daemon.close();
		}
	});

	test("no answer in time is an error, and the connection is dropped", async () => {
		const daemon = await fakeDaemon("silent.sock", () => {});
		try {
			await assert.rejects(askAgent(daemon.path, { cmd: "screenshot" }, 150), /did not answer in time/);
		} finally {
			await daemon.close();
		}
	});

	test("the abort signal stops the wait", async () => {
		const daemon = await fakeDaemon("abort.sock", () => {});
		try {
			const controller = new AbortController();
			const pending = askAgent(daemon.path, { cmd: "screenshot" }, 5000, controller.signal);
			setTimeout(() => controller.abort(), 50);
			await assert.rejects(pending, /the screenshot was stopped/);
		} finally {
			await daemon.close();
		}
	});
});

describe("takeScreenshot: the tool's result", () => {
	test("the press picture comes back as text and an image, and the request names the mode", async () => {
		const daemon = await fakeDaemon("press.sock", (request, socket) => socket.end(`${JSON.stringify(PRESS_REPLY)}\n`));
		try {
			const result = await takeScreenshot(undefined, { KDE_AGENT_SOCKET: daemon.path });
			assert.deepEqual(daemon.seen, [{ cmd: "screenshot", mode: "window" }], "the default mode is the window");
			assert.equal(result.isError, undefined);
			assert.deepEqual(result.content, [
				{ type: "text", text: "Screenshot from the key press, 3 s old (monitor)." },
				{ type: "image", data: "QUJD", mimeType: "image/jpeg" },
			]);
			assert.deepEqual(result.details, { ok: true, source: "press", mode: "monitor", ageS: 2.6 });
		} finally {
			await daemon.close();
		}
	});

	test("a new picture of the mode asked is labelled new", async () => {
		const daemon = await fakeDaemon("new.sock", (request, socket) =>
			socket.end(`${JSON.stringify({ ok: true, source: "new", age_s: 0, mode: "monitor", mime: "image/jpeg", data: "eHl6", width: 1920, height: 804 })}\n`),
		);
		try {
			const result = await takeScreenshot("monitor", { KDE_AGENT_SOCKET: daemon.path });
			assert.deepEqual(daemon.seen, [{ cmd: "screenshot", mode: "monitor" }]);
			assert.equal(result.content[0].text, "New screenshot (monitor).");
			assert.equal(result.content[1].data, "eHl6");
		} finally {
			await daemon.close();
		}
	});

	test("an error from the daemon is text with isError, and no image", async () => {
		const daemon = await fakeDaemon("err.sock", (request, socket) =>
			socket.end(`${JSON.stringify({ ok: false, error: "the screenshot failed (exit 3): spectacle: no display" })}\n`),
		);
		try {
			const result = await takeScreenshot("window", { KDE_AGENT_SOCKET: daemon.path });
			assert.equal(result.isError, true);
			assert.deepEqual(result.content, [{ type: "text", text: "ERROR: the screenshot failed (exit 3): spectacle: no display" }]);
			assert.equal(result.details.ok, false);
		} finally {
			await daemon.close();
		}
	});

	test("no daemon is text with isError (the tool never throws)", async () => {
		const result = await takeScreenshot("window", { KDE_AGENT_SOCKET: join(DIR, "nobody.sock") });
		assert.equal(result.isError, true);
		assert.match(result.content[0].text, /^ERROR: the KDE agent is not running/);
	});

	test("an ok reply without a picture is an error", async () => {
		const daemon = await fakeDaemon("nodata.sock", (request, socket) => socket.end(`${JSON.stringify({ ok: true, source: "new" })}\n`));
		try {
			const result = await takeScreenshot("window", { KDE_AGENT_SOCKET: daemon.path });
			assert.equal(result.isError, true);
			assert.equal(result.content[0].text, "ERROR: the KDE agent sent no picture");
		} finally {
			await daemon.close();
		}
	});
});

describe("registration", () => {
	test("registerScreenshot adds the screenshot tool with an optional window or monitor mode", () => {
		const pi = fakePi();
		registerScreenshot(pi, Type);
		assert.equal(pi.tools.length, 1);
		const tool = pi.tools[0];
		assert.equal(tool.name, SCREENSHOT_TOOL);
		assert.equal(typeof tool.execute, "function");
		assert.deepEqual(tool.parameters.required ?? [], [], "mode is optional");
		assert.deepEqual(tool.parameters.properties.mode.enum, ["window", "monitor"]);
		assert.equal(tool.parameters.properties.mode.type, "string");
		assert.match(tool.description, /Screen:/);
	});

	const withMode = (value, fn) => {
		const saved = process.env.KDE_AGENT_MODE;
		if (value === undefined) delete process.env.KDE_AGENT_MODE;
		else process.env.KDE_AGENT_MODE = value;
		try {
			return fn();
		} finally {
			if (saved === undefined) delete process.env.KDE_AGENT_MODE;
			else process.env.KDE_AGENT_MODE = saved;
		}
	};

	test("the KDE agent (KDE_AGENT_MODE=1) gets the screenshot tool next to desktop_script", () => {
		const names = withMode("1", () => {
			const pi = fakePi();
			extension(pi);
			return pi.tools.map((tool) => tool.name);
		});
		assert.ok(names.includes("screenshot"), `registered: ${names.join(", ")}`);
		assert.ok(names.includes("desktop_script"));
	});

	test("a terminal session gets desktop_script but no screenshot tool", () => {
		const names = withMode(undefined, () => {
			const pi = fakePi();
			extension(pi);
			return pi.tools.map((tool) => tool.name);
		});
		assert.ok(!names.includes("screenshot"), `registered: ${names.join(", ")}`);
		assert.ok(names.includes("desktop_script"));
	});

	test("the island labels the tool as looking at the screen", () => {
		assert.equal(pill.toolLabel("screenshot", { mode: "monitor" }), "Looking at the screen");
		assert.equal(pill.toolLabel("screenshot", undefined), "Looking at the screen");
	});
});
