// Seam: hub/peers.mjs — the peer allow-list parser and check (PI_REMOTE_ALLOWED_PEERS,
// ADR 0009). Pure functions only; the live HTTP and WebSocket refusal is in
// peers-boundary.test.mjs.
import { test } from "node:test";
import assert from "node:assert/strict";
import { describeAllowedPeers, isPeerAllowed, normalizePeer, parseAllowedPeers } from "../hub/peers.mjs";

test("an unset, empty or blank list means every address may connect", () => {
  for (const raw of [undefined, null, "", "   ", "\n"]) {
    assert.equal(parseAllowedPeers(raw), null, `raw ${JSON.stringify(raw)}`);
    assert.equal(isPeerAllowed(parseAllowedPeers(raw), "203.0.113.9"), true);
  }
  assert.equal(describeAllowedPeers(null), "off (any address may connect)");
});

test("entries are comma-separated and surrounding whitespace is ignored", () => {
  const allowed = parseAllowedPeers(" 10.9.9.9 ,127.0.0.1,\n<lan-host> ,");
  assert.deepEqual([...allowed].sort(), ["10.9.9.9", "127.0.0.1", "<lan-host>"]);
});

test("only an exact address is accepted; CIDR, names and garbage stop the hub", () => {
  for (const bad of ["10.0.0.0/24", "pi.example", "10.9.9", "010.0.0.1", "10.9.9.9 10.9.9.8", ",", " , "]) {
    assert.throws(() => parseAllowedPeers(bad), Error, `entry ${JSON.stringify(bad)} must be refused`);
  }
});

test("an IPv4-mapped IPv6 peer matches its IPv4 entry", () => {
  const allowed = parseAllowedPeers("10.9.9.9");
  assert.equal(normalizePeer("::ffff:10.9.9.9"), "10.9.9.9");
  assert.equal(isPeerAllowed(allowed, "::ffff:10.9.9.9"), true);
  assert.equal(isPeerAllowed(allowed, "::ffff:10.9.9.8"), false);
});

test("IPv6 addresses compare in canonical form", () => {
  const allowed = parseAllowedPeers("FE80:0:0::1");
  assert.equal(isPeerAllowed(allowed, "fe80::1"), true);
  assert.equal(isPeerAllowed(allowed, "fe80::2"), false);
});

test("a peer not on the list is refused, and a missing address is refused", () => {
  const allowed = parseAllowedPeers("10.9.9.9");
  assert.equal(isPeerAllowed(allowed, "127.0.0.1"), false);
  assert.equal(isPeerAllowed(allowed, undefined), false);
  assert.equal(isPeerAllowed(allowed, ""), false);
  assert.equal(isPeerAllowed(allowed, "10.9.9.9"), true);
});

test("a zone-scoped IPv6 address is not an exact address", () => {
  assert.equal(normalizePeer("fe80::1%eth0"), null);
  assert.throws(() => parseAllowedPeers("fe80::1%eth0"), Error);
});

test("the description lists the normalized entries", () => {
  assert.equal(describeAllowedPeers(parseAllowedPeers("10.9.9.9,::ffff:127.0.0.1")), "10.9.9.9, 127.0.0.1");
});
