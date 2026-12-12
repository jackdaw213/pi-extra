// Fake computer-use-linux MCP server for desktop-script client tests.
// Speaks newline-delimited JSON-RPC like `computer-use-linux mcp`. The script
// text picks the behaviour:
//   PID      reply at once with this process's pid
//   SLOW     reply after 150 ms
//   HANG     never reply
//   EXIT     exit the process without a reply
//   TIMEOUT  reply with the REPL's own timeout text (isError, plain text)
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
