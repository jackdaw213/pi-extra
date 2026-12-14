// Seam: shared/knock.mjs — the signed spawn knock (ADR 0009). The canonical
// text is written out in the test on purpose: it pins the wire format for any
// other implementation of the hub or the stub.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHmac } from "node:crypto";
import { signKnock, verifyKnock } from "../shared/knock.mjs";

const TOKEN = "f3a1c9d0e2b4a6978c5d3e1f0a2b4c6d8e9f1a3b5c7d9e0f2a4b6c8d0e1f3a5b";
const NOW = 1_700_000_000_000;
const WINDOW = 60_000;

// What the hub puts on the wire: the signed fields, URL-encoded.
function wire(fields) {
  return new URLSearchParams(fields);
}

test("a knock signed with the machine token verifies with the same token", () => {
  const fields = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  assert.deepEqual(verifyKnock({ token: TOKEN, params: wire(fields), now: NOW }), {
    ok: true,
    name: "work",
    kind: "temp",
  });
});

test("signKnock returns only the signed fields, all strings, and never the token", () => {
  const fields = signKnock({ token: TOKEN, name: "x", kind: "normal", now: NOW });
  assert.deepEqual(Object.keys(fields).sort(), ["kind", "name", "nonce", "sig", "ts"]);
  for (const value of Object.values(fields)) assert.equal(typeof value, "string");
  assert.ok(!Object.values(fields).includes(TOKEN));
  assert.equal(fields.ts, String(NOW));
  assert.match(fields.nonce, /^[0-9a-f]{32}$/);
  assert.match(fields.sig, /^[0-9a-f]{64}$/);
});

test("the signature is HMAC-SHA256 over the documented canonical text", () => {
  const nonce = "0".repeat(32);
  const sig = createHmac("sha256", TOKEN)
    .update(`pi-remote-knock\n${NOW}\n${nonce}\ntemp\nwork`)
    .digest("hex");
  assert.deepEqual(signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW, nonce }), {
    ts: String(NOW),
    nonce,
    name: "work",
    kind: "temp",
    sig,
  });
});

test("a missing name is signed as the empty string and verifies without a name param", () => {
  const fields = signKnock({ token: TOKEN, kind: "temp", now: NOW });
  assert.equal(fields.name, "");
  const { name: _dropped, ...withoutName } = fields;
  assert.deepEqual(verifyKnock({ token: TOKEN, params: wire(withoutName), now: NOW }), {
    ok: true,
    name: "",
    kind: "temp",
  });
});

test("names with URL, quote and newline characters survive the wire round trip", () => {
  const name = "a&b=c d\u00e9 \"q\" 'x' $(id)\nsecond line";
  const fields = signKnock({ token: TOKEN, name, kind: "temp", now: NOW });
  assert.deepEqual(verifyKnock({ token: TOKEN, params: wire(fields), now: NOW }), {
    ok: true,
    name,
    kind: "temp",
  });
});

test("a plain object of strings verifies the same as URLSearchParams", () => {
  const fields = signKnock({ token: TOKEN, name: "obj", kind: "normal", now: NOW });
  assert.equal(verifyKnock({ token: TOKEN, params: { ...fields }, now: NOW }).ok, true);
});

test("a wrong token does not verify", () => {
  const fields = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  assert.deepEqual(verifyKnock({ token: "0".repeat(64), params: wire(fields), now: NOW }), {
    ok: false,
    error: "bad signature",
  });
});

test("a timestamp older than the window does not verify", () => {
  const fields = signKnock({ token: TOKEN, name: "w", kind: "temp", now: NOW - WINDOW - 1 });
  assert.equal(verifyKnock({ token: TOKEN, params: wire(fields), now: NOW }).ok, false);
});

test("a timestamp in the future beyond the window does not verify", () => {
  const fields = signKnock({ token: TOKEN, name: "w", kind: "temp", now: NOW + WINDOW + 1 });
  assert.equal(verifyKnock({ token: TOKEN, params: wire(fields), now: NOW }).ok, false);
});

test("a timestamp exactly at the window edge verifies in both directions", () => {
  const past = signKnock({ token: TOKEN, name: "w", kind: "temp", now: NOW - WINDOW });
  const future = signKnock({ token: TOKEN, name: "w", kind: "temp", now: NOW + WINDOW });
  assert.equal(verifyKnock({ token: TOKEN, params: wire(past), now: NOW }).ok, true);
  assert.equal(verifyKnock({ token: TOKEN, params: wire(future), now: NOW }).ok, true);
});

test("a changed name does not verify", () => {
  const fields = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  const changed = { ...fields, name: "other" };
  assert.deepEqual(verifyKnock({ token: TOKEN, params: wire(changed), now: NOW }), {
    ok: false,
    error: "bad signature",
  });
});

test("a changed kind does not verify", () => {
  const fields = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  assert.equal(verifyKnock({ token: TOKEN, params: wire({ ...fields, kind: "normal" }), now: NOW }).ok, false);
});

test("a changed timestamp or nonce does not verify", () => {
  const fields = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  assert.equal(verifyKnock({ token: TOKEN, params: wire({ ...fields, ts: String(NOW + 1) }), now: NOW }).ok, false);
  assert.equal(verifyKnock({ token: TOKEN, params: wire({ ...fields, nonce: "1".repeat(32) }), now: NOW }).ok, false);
});

test("a knock without a signature does not verify", () => {
  const { sig: _dropped, ...unsigned } = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  assert.deepEqual(verifyKnock({ token: TOKEN, params: wire(unsigned), now: NOW }), {
    ok: false,
    error: "missing signature",
  });
});

test("a malformed signature does not verify", () => {
  const fields = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  for (const sig of ["", "abc", "z".repeat(64), fields.sig.toUpperCase().slice(0, 63) + "G"]) {
    assert.equal(verifyKnock({ token: TOKEN, params: wire({ ...fields, sig }), now: NOW }).ok, false, `sig ${sig}`);
  }
});

test("the raw machine token alone is not accepted", () => {
  assert.deepEqual(verifyKnock({ token: TOKEN, params: wire({ token: TOKEN, name: "work", kind: "temp" }), now: NOW }), {
    ok: false,
    error: "missing signature",
  });
});

test("an unknown kind does not verify, and signKnock refuses to sign one", () => {
  const fields = signKnock({ token: TOKEN, name: "work", kind: "temp", now: NOW });
  assert.equal(verifyKnock({ token: TOKEN, params: wire({ ...fields, kind: "bogus" }), now: NOW }).ok, false);
  for (const kind of [undefined, "", "Temp", "temp ", "other"]) {
    assert.throws(() => signKnock({ token: TOKEN, name: "w", kind, now: NOW }), Error, `kind ${kind}`);
  }
});

test("an empty or missing token is refused on both sides", () => {
  assert.throws(() => signKnock({ token: "", name: "w", kind: "temp", now: NOW }), Error);
  const fields = signKnock({ token: TOKEN, name: "w", kind: "temp", now: NOW });
  assert.equal(verifyKnock({ token: "", params: wire(fields), now: NOW }).ok, false);
  assert.equal(verifyKnock({ token: undefined, params: wire(fields), now: NOW }).ok, false);
});
