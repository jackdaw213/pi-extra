// pi-remote spawn knock — signed fields for the cold-start stub (docs/SPEC.md
// §6, §11; ADR 0009). Plain ESM, zero deps.
//
// The hub knocks a machine's stub with GET /spawn?ts=&nonce=&name=&kind=&sig=.
// sig = hex HMAC-SHA256, keyed with the machine token, over the canonical text
// built by canonicalText(). The token itself never crosses the network. A
// captured knock can be replayed only inside the time window, and a replay
// repeats the same spawn request (same name and kind).

import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";

const DOMAIN = "pi-remote-knock";
const SESSION_KINDS = ["temp", "normal"];
export const DEFAULT_KNOCK_WINDOW_MS = 60_000;

function canonicalText({ ts, nonce, kind, name }) {
  return `${DOMAIN}\n${ts}\n${nonce}\n${kind}\n${name}`;
}

function macOf(token, fields) {
  return createHmac("sha256", token).update(canonicalText(fields)).digest("hex");
}

// Returns the URLSearchParams-ready fields, all strings: { ts, nonce, name, kind, sig }.
export function signKnock({ token, name, kind, now = Date.now(), nonce = randomBytes(16).toString("hex") }) {
  if (typeof token !== "string" || token.length === 0) throw new Error("signKnock: machine token is required");
  if (!SESSION_KINDS.includes(kind)) throw new Error(`signKnock: invalid kind ${JSON.stringify(kind)}`);
  if (!Number.isSafeInteger(now)) throw new Error("signKnock: now must be an integer (ms since epoch)");
  const fields = { ts: String(now), nonce, name: name == null ? "" : String(name), kind };
  return { ...fields, sig: macOf(token, fields) };
}

// `params` is a URLSearchParams or a plain object of strings. Returns
// { ok: true, name, kind } or { ok: false, error }. The token is never in params.
export function verifyKnock({ token, params, now = Date.now(), windowMs = DEFAULT_KNOCK_WINDOW_MS }) {
  const refuse = (error) => ({ ok: false, error });
  if (typeof token !== "string" || token.length === 0) return refuse("no machine token configured");

  const field = (key) => {
    const v = typeof params?.get === "function" ? params.get(key) : params?.[key];
    return typeof v === "string" ? v : null;
  };

  const sig = field("sig");
  if (sig === null) return refuse("missing signature");
  if (!/^[0-9a-f]{64}$/.test(sig)) return refuse("malformed signature");

  const ts = field("ts");
  if (ts === null) return refuse("missing timestamp");
  if (!/^\d{1,15}$/.test(ts)) return refuse("malformed timestamp");
  if (Math.abs(now - Number(ts)) > windowMs) return refuse("timestamp outside the allowed window");

  const nonce = field("nonce");
  if (nonce === null) return refuse("missing nonce");
  if (!/^[0-9a-f]{32}$/.test(nonce)) return refuse("malformed nonce");

  const kind = field("kind");
  if (!SESSION_KINDS.includes(kind)) return refuse("invalid kind");

  const name = field("name") ?? "";

  const expected = Buffer.from(macOf(token, { ts, nonce, kind, name }), "hex");
  if (!timingSafeEqual(expected, Buffer.from(sig, "hex"))) return refuse("bad signature");
  return { ok: true, name, kind };
}
