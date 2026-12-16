// session-name (../../session-name/index.ts) in RPC mode: the KDE agent's questions name a session,
// the title is made from the question (not the memory block), and naming never blocks the input.
import { test, describe } from "node:test";
import assert from "node:assert/strict";

const { default: sessionAutoname } = await import("../../session-name/index.ts");

function fakePi(name) {
	const handlers = {};
	const state = { name, set: [] };
	const pi = {
		on(event, handler) {
			handlers[event] = handler;
		},
		getSessionName() {
			return state.name;
		},
		setSessionName(title) {
			state.name = title;
			state.set.push(title);
		},
	};
	sessionAutoname(pi);
	return { handlers, state };
}

function fakeCtx(reply, calls) {
	const model = { id: "local", provider: "strata" };
	return {
		model: undefined,
		modelRegistry: {
			find: (provider, id) => (provider === "strata" && id === "local" ? model : undefined),
			getAll: () => [model],
			streamSimple(m, context, options) {
				calls.push({ model: m, context, options });
				if (reply instanceof Error) throw reply;
				return { result: async () => ({ content: [{ type: "text", text: reply }] }) };
			},
		},
	};
}

async function settle(predicate) {
	for (let i = 0; i < 200 && !predicate(); i++) await new Promise((resolve) => setTimeout(resolve, 5));
}

const MEMORY =
	"Operator memory. These are facts the operator told you before.\n- [m1] picture in the bottom right\n\nOperator says: ";

describe("session-name in RPC mode", () => {
	test("an RPC question names an unnamed session with the model's title", async () => {
		const { handlers, state } = fakePi(undefined);
		const calls = [];
		const returned = handlers.input({ source: "rpc", text: "how do I build a nether portal" }, fakeCtx("Nether portal build", calls));
		assert.equal(returned, undefined, "the input handler answers at once");
		await settle(() => state.set.length > 0);
		assert.deepEqual(state.set, ["Nether portal build"]);
	});

	test("the title call is made from the question, not from the memory block", async () => {
		const { handlers, state } = fakePi(undefined);
		const calls = [];
		handlers.input({ source: "rpc", text: MEMORY + "what is 2+2" }, fakeCtx("Simple sum", calls));
		await settle(() => state.set.length > 0);
		assert.equal(calls.length, 1);
		assert.equal(calls[0].context.messages[0].content[0].text, "what is 2+2");
	});

	test("typed input is still named; extension input is not", async () => {
		const typed = fakePi(undefined);
		typed.handlers.input({ source: "interactive", text: "typed question" }, fakeCtx("Typed title", []));
		await settle(() => typed.state.set.length > 0);
		assert.deepEqual(typed.state.set, ["Typed title"]);

		const extension = fakePi(undefined);
		const calls = [];
		extension.handlers.input({ source: "extension", text: "sent by an extension" }, fakeCtx("Nope", calls));
		await new Promise((resolve) => setTimeout(resolve, 30));
		assert.equal(calls.length, 0);
		assert.deepEqual(extension.state.set, []);
	});

	test("slash commands and a named session are left alone", async () => {
		const command = fakePi(undefined);
		command.handlers.input({ source: "rpc", text: "/skill:web-fetch-fallback x" }, fakeCtx("Nope", []));
		const named = fakePi("Operator's name");
		named.handlers.input({ source: "rpc", text: "a question" }, fakeCtx("Nope", []));
		await new Promise((resolve) => setTimeout(resolve, 30));
		assert.deepEqual(command.state.set, []);
		assert.deepEqual(named.state.set, []);
	});

	test("one attempt per session; a new session is named again", async () => {
		const { handlers, state } = fakePi(undefined);
		handlers.input({ source: "rpc", text: "first question" }, fakeCtx("First title", []));
		await settle(() => state.set.length > 0);
		state.name = undefined; // a new conversation: no name yet
		handlers.input({ source: "rpc", text: "second question" }, fakeCtx("Second title", []));
		await new Promise((resolve) => setTimeout(resolve, 30));
		assert.deepEqual(state.set, ["First title"], "the same session is not named twice");

		handlers.session_start({ reason: "new" });
		handlers.input({ source: "rpc", text: "third question" }, fakeCtx("Third title", []));
		await settle(() => state.set.length > 1);
		assert.deepEqual(state.set, ["First title", "Third title"]);
	});

	test("a session that runs on strata is named from the prompt words", async () => {
		// strata holds one conversation: a title call would evict the session's KV cache.
		const { handlers, state } = fakePi(undefined);
		const calls = [];
		const ctx = fakeCtx("Strata title", calls);
		ctx.model = { id: "local", provider: "strata" };
		handlers.input({ source: "rpc", text: "how do I build a nether portal" }, ctx);
		await settle(() => state.set.length > 0);
		assert.deepEqual(calls, [], "no title call on a strata session");
		assert.deepEqual(state.set, ["how do I build a"]);
	});

	test("a model failure falls back to the first words of the question", async () => {
		const { handlers, state } = fakePi(undefined);
		handlers.input({ source: "rpc", text: "what is a nether portal and how big" }, fakeCtx(new Error("down"), []));
		await settle(() => state.set.length > 0);
		assert.deepEqual(state.set, ["what is a nether portal"]);
	});

	test("a model that never answers does not hold the input", () => {
		const { handlers, state } = fakePi(undefined);
		const hung = {
			model: undefined,
			modelRegistry: {
				find: () => ({ id: "local", provider: "strata" }),
				streamSimple: () => ({ result: () => new Promise(() => {}) }),
			},
		};
		const returned = handlers.input({ source: "rpc", text: "a question" }, hung);
		assert.equal(returned, undefined);
		assert.deepEqual(state.set, [], "the title comes later or never; the turn is not held");
	});
});
