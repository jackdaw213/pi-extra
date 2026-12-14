// Seam: shared/spawn.mjs buildSpawnArgs — sandbox parity (ADR 0002) with a
// session-kind environment property (ADR 0006).
//
// The BASE_ARGS snapshot below was captured from buildSpawnArgs BEFORE the
// kind property existed (git 7a21422). It is the independent source of truth:
// everything except the kind property must stay byte-identical.
import { test } from "node:test";
import assert from "node:assert/strict";
import { buildSpawnArgs } from "../shared/spawn.mjs";

const PI_BIN = "/usr/lib/pi-bolt/pi";

const BASE_ARGS = [
  "--user",
  "--collect",
  "--quiet",
  "--expand-environment=no",
  "--description=pi agent sandbox (remote)",
  "--property=WorkingDirectory=/home/jackdaw/.pi",
  "--property=ProtectSystem=strict",
  "--property=ProtectHome=read-only",
  "--property=ReadWritePaths=/home/jackdaw/.pi",
  "--property=ReadWritePaths=/home/jackdaw/.cache",
  "--property=ReadWritePaths=/home/jackdaw/.npm",
  "--property=ReadWritePaths=/tmp",
  "--property=NoNewPrivileges=yes",
  "--property=ProtectKernelTunables=yes",
  "--property=ProtectKernelModules=yes",
  "--property=ProtectControlGroups=yes",
  "--property=ProtectClock=yes",
  "--property=ProtectHostname=yes",
  "--property=RestrictSUIDSGID=yes",
  "--property=RestrictNamespaces=yes",
  "--property=LockPersonality=yes",
  "--",
  "sh",
  "-c",
  'sleep infinity | exec "$0" --mode rpc --name "$1"',
  PI_BIN,
  "remote session",
];

function kindProperty(kind) {
  return `--property=Environment=PI_REMOTE_SESSION_KIND=${kind}`;
}

test("buildSpawnArgs injects PI_REMOTE_SESSION_KIND=temp for kind temp", () => {
  const args = buildSpawnArgs({ piBin: PI_BIN, kind: "temp" });
  assert.ok(args.includes(kindProperty("temp")), `expected env property in ${JSON.stringify(args)}`);
});

test("buildSpawnArgs injects PI_REMOTE_SESSION_KIND=normal for kind normal", () => {
  const args = buildSpawnArgs({ piBin: PI_BIN, kind: "normal" });
  assert.ok(args.includes(kindProperty("normal")));
});

test("buildSpawnArgs defaults to temp when kind is absent", () => {
  for (const absent of [undefined, null]) {
    const args = buildSpawnArgs({ piBin: PI_BIN, kind: absent });
    assert.ok(args.includes(kindProperty("temp")), `kind ${absent} must default to temp`);
  }
});

test("buildSpawnArgs rejects kinds outside the whitelist", () => {
  for (const bad of ["", "Temp", "TEMP", "throwaway", "temp ", "normal;rm", 1, {}]) {
    assert.throws(() => buildSpawnArgs({ piBin: PI_BIN, kind: bad }), Error, `kind ${JSON.stringify(bad)} must throw`);
  }
});

test("buildSpawnArgs keeps every other property byte-identical to the pre-kind list", () => {
  for (const kind of ["temp", "normal", undefined]) {
    const args = buildSpawnArgs({ piBin: PI_BIN, kind, name: "remote session" });
    // Exactly one injected env property, and the rest is byte-identical.
    const envProps = args.filter((a) => a.startsWith("--property=Environment=PI_REMOTE_SESSION_KIND="));
    assert.equal(envProps.length, 1, `exactly one kind env property for kind ${kind}`);
    const rest = args.filter((a) => !envProps.includes(a));
    assert.deepEqual(rest, BASE_ARGS);
    // And the one injected property carries exactly the expected kind.
    assert.equal(envProps[0], kindProperty(kind === undefined ? "temp" : kind));
  }
});

// --- session name: argv item, never shell text ---------------------------------

const SCRIPT = 'sleep infinity | exec "$0" --mode rpc --name "$1"';

// The last six items: the command separator, sh, its -c flag, the constant
// script, then the binary and the name as positional parameters.
function commandTail(args) {
  return args.slice(-6);
}

test("shell syntax in a session name stays one argv item and the script stays constant", () => {
  const names = [
    "`id`",
    "$(id)",
    "${HOME}",
    "it's \"quoted\"",
    "back\\slash; rm -rf ~",
  ];
  for (const name of names) {
    const args = buildSpawnArgs({ piBin: PI_BIN, name });
    assert.deepEqual(commandTail(args), ["--", "sh", "-c", SCRIPT, PI_BIN, name], `name ${name}`);
    assert.equal(args.filter((a) => a === name).length, 1, `name ${name} appears once as an argv item`);
  }
});

test("a newline in a session name is removed, leaving one argv item", () => {
  const args = buildSpawnArgs({ piBin: PI_BIN, name: "first\nsecond" });
  assert.deepEqual(commandTail(args), ["--", "sh", "-c", SCRIPT, PI_BIN, "firstsecond"]);
});

test("the shell script is the same constant for every name and binary", () => {
  const scripts = new Set(
    ["a", "$(id)", undefined].map((name) => commandTail(buildSpawnArgs({ piBin: PI_BIN, name }))[3])
  );
  assert.deepEqual([...scripts], [SCRIPT]);
});

test("the systemd option that stops environment expansion is always present", () => {
  assert.ok(buildSpawnArgs({ piBin: PI_BIN, name: "$HOME" }).includes("--expand-environment=no"));
});

test("an absent, empty or control-only name becomes the default name", () => {
  for (const name of [undefined, null, "", "\n\t", "\u0000\u007f"]) {
    assert.equal(commandTail(buildSpawnArgs({ piBin: PI_BIN, name }))[5], "remote session", `name ${JSON.stringify(name)}`);
  }
});

test("control characters are removed and surrounding spaces trimmed; other characters are kept", () => {
  const cases = [
    ["  hello  ", "hello"],
    ["a\u0000b\u001fc\u007fd", "abcd"],
    ["Caf\u00e9 \u2615 $x", "Caf\u00e9 \u2615 $x"],
  ];
  for (const [input, expected] of cases) {
    assert.equal(commandTail(buildSpawnArgs({ piBin: PI_BIN, name: input }))[5], expected);
  }
});

test("a session name is capped at 100 characters (code points)", () => {
  const long = buildSpawnArgs({ piBin: PI_BIN, name: "x".repeat(150) });
  assert.equal(commandTail(long)[5], "x".repeat(100));
  const emoji = buildSpawnArgs({ piBin: PI_BIN, name: "\u{1F600}".repeat(101) });
  assert.equal(Array.from(commandTail(emoji)[5]).length, 100);
});
