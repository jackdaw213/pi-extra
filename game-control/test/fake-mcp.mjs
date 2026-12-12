// Fake computer-use-linux MCP server for desktop-script client tests.
// Speaks newline-delimited JSON-RPC like `computer-use-linux mcp`. The script
// text picks the behaviour:
//   PID      reply at once with this process's pid
//   SLOW     reply after 150 ms
//   HANG     never reply
//   EXIT     exit the process without a reply
//   TIMEOUT  reply with the REPL's own timeout text (isError, plain text)
//   SHOWFILE:<path>  reply with value {__gcShow: path}, and attach an image block as the
//            REPL does for a screenshot the script did not return (it must not be sent)
//   LOGS:[..] reply with those log lines (a JSON array); FAIL in the code makes the run fail
//   TAIL     reply with value {tail}: the last 400 characters of the code (the prelude is longer than a value)
//   other    reply with {ok:true, value: {code, concurrent}}
// `concurrent` is true when a call arrives while another is still unanswered.

let buffer = "";
let pending = 0;

function send(message) {
	process.stdout.write(`${JSON.stringify(message)}\n`);
}

function handleCall(id, code) {
	if (code.includes("HANG")) return;
	if (code.includes("EXIT")) process.exit(3);
	const concurrent = pending > 0;
	pending++;
	const reply = (text, isError = false) => {
		pending--;
		send({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text }], isError } });
	};
	if (code.includes("TIMEOUT")) {
		reply("JavaScript REPL execution timed out after 1000ms; worker was reset.", true);
		return;
	}
	const shown = /SHOWFILE:(\S+)/.exec(code);
	if (shown) {
		const text = JSON.stringify({ ok: true, value: { __gcShow: shown[1] }, logs: [], error: null, elapsed_ms: 1 });
		pending--;
		send({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text }, { type: "image", data: "UkVQTA==", mimeType: "image/png" }], isError: false } });
		return;
	}
	const logged = /LOGS:(\[.*\])/.exec(code);
	if (logged) {
		const ok = !code.includes("FAIL");
		reply(JSON.stringify({ ok, value: ok ? 1 : null, logs: JSON.parse(logged[1]), error: ok ? null : "boom", elapsed_ms: 1 }), !ok);
		return;
	}
	if (code.includes("TAIL")) {
		reply(JSON.stringify({ ok: true, value: { tail: code.slice(-400) }, logs: [], error: null, elapsed_ms: 0 }));
		return;
	}
	if (code.includes("PID")) {
		reply(JSON.stringify({ ok: true, value: process.pid, logs: [], error: null, elapsed_ms: 0 }));
		return;
	}
	setTimeout(
		() => reply(JSON.stringify({ ok: true, value: { code, concurrent }, logs: [], error: null, elapsed_ms: 1 })),
		code.includes("SLOW") ? 150 : 0,
	);
}

process.stdin.setEncoding("utf8");
process.stdin.on("data", (chunk) => {
	buffer += chunk;
	let newline = buffer.indexOf("\n");
	while (newline >= 0) {
		const line = buffer.slice(0, newline);
		buffer = buffer.slice(newline + 1);
		newline = buffer.indexOf("\n");
		if (!line.trim()) continue;
		const message = JSON.parse(line);
		if (message.method === "initialize") {
			send({ jsonrpc: "2.0", id: message.id, result: { protocolVersion: "2025-06-18", capabilities: {}, serverInfo: { name: "fake", version: "0" } } });
		} else if (message.method === "tools/call") {
			handleCall(message.id, String(message.params?.arguments?.code ?? ""));
		}
	}
});
