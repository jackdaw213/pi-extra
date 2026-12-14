// Hub peer allow-list (docs/SPEC.md §5, ADR 0009). Env PI_REMOTE_ALLOWED_PEERS:
// comma-separated exact IP addresses that may reach the hub. Unset or blank =
// every address may connect (the default). The check uses the TCP peer
// address; behind a reverse proxy that is the proxy's address. Plain ESM.

import { isIP } from "node:net";

// Canonical form of a peer address: IPv4-mapped IPv6 (::ffff:a.b.c.d) becomes
// a.b.c.d, IPv6 is lower-cased and compressed. Returns null when the value is
// not an exact IP address.
export function normalizePeer(address) {
  if (typeof address !== "string") return null;
  let ip = address.trim();
  const mapped = /^::ffff:(\d{1,3}(?:\.\d{1,3}){3})$/i.exec(ip);
  if (mapped) ip = mapped[1];
  const kind = isIP(ip);
  if (kind === 4) return ip;
  if (kind === 6) {
    try {
      return new URL(`http://[${ip}]/`).hostname.slice(1, -1);
    } catch {
      return null; // e.g. a zone-scoped address: not an exact address
    }
  }
  return null;
}

// Returns null (allow all) or a Set of normalized addresses. Throws on any
// entry that is not an exact IP address, so a typo stops the hub at start
// instead of silently opening or closing it.
export function parseAllowedPeers(raw) {
  if (raw === undefined || raw === null || String(raw).trim() === "") return null;
  const entries = String(raw)
    .split(",")
    .map((e) => e.trim())
    .filter((e) => e.length > 0);
  if (entries.length === 0) {
    throw new Error("PI_REMOTE_ALLOWED_PEERS has no addresses; leave it empty to allow all peers");
  }
  const allowed = new Set();
  for (const entry of entries) {
    const ip = normalizePeer(entry);
    if (ip === null) {
      throw new Error(`PI_REMOTE_ALLOWED_PEERS: "${entry}" is not an exact IP address (no CIDR, no names)`);
    }
    allowed.add(ip);
  }
  return allowed;
}

export function isPeerAllowed(allowed, remoteAddress) {
  if (allowed === null) return true;
  const ip = normalizePeer(remoteAddress);
  return ip !== null && allowed.has(ip);
}

export function describeAllowedPeers(allowed) {
  return allowed === null ? "off (any address may connect)" : [...allowed].join(", ");
}
