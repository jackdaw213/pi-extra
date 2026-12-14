# ADR 0009 — Transport hardening

Date: 2026-12-14
Amends: ADR 0005 (transport and cold-start knock)

## Status

Accepted. Amends ADR 0005: see this ADR for the transport and the cold-start knock.

## Context

A security audit on 2026-12-14 found four weak points:

1. The hub knocked a machine's cold-start stub with
   `GET http://<machine>:8788/spawn?token=<machine token>`. The machine token
   crossed the LAN in clear text. Any host that saw the request could read it.
2. The spawn command put the session name into a `sh -c` text. The filter
   removed only some quote characters. A backtick or `$(...)` in a name ran as
   shell code. systemd 254 and later also expand `${VAR}` in command arguments.
3. The hub listened on every address and accepted every peer.
4. Machines and phones used the plain WebSocket (`ws://`) to the hub on the
   LAN. The lab reverse proxy already serves the hub with a valid TLS
   certificate at `wss://`, but the machines did not use it.

## Decision

- **Spawn command.** The shell script is a constant. The pi binary and the
  session name go in as positional parameters (`$0`, `$1`), so they are never
  shell text. The name loses control characters, is trimmed and is capped at
  100 characters. An empty name becomes `remote session`. The systemd-run
  options add `--expand-environment=no`. All other sandbox properties stay as
  ADR 0002 sets them.
- **Signed knock.** The hub sends `ts`, `nonce`, `name`, `kind` and `sig`. The
  `sig` is a hex HMAC-SHA256, keyed with the machine token, over this text:
  `pi-remote-knock\n<ts>\n<nonce>\n<kind>\n<name>`. The stub accepts a knock
  only when the signature verifies and `ts` is within 60 seconds of the stub
  clock. A `token` parameter alone is refused. The machine token never crosses
  the network. The code is in `shared/knock.mjs`.
- **Peer allow-list.** Env `PI_REMOTE_ALLOWED_PEERS` takes a comma-separated
  list of exact IP addresses. Unset or blank means any peer may connect (the
  old behavior). When set, the hub answers other peers with HTTP 403
  (`{"error":"Forbidden."}`). It answers a WebSocket upgrade with
  `HTTP/1.1 403 Forbidden` and closes the socket. The check uses the TCP peer
  address. The hub does not read forwarded-address headers.
- **TLS at the proxy.** Machines use `wss://` through the reverse proxy. That
  form is the documented one. The install script warns on `ws://` to any host
  except loopback, because the machine token is sent on connect.

## Consequences

- Deploy the hub and the stub together. The new hub sends no token, so an old
  stub refuses its knock. The new stub refuses an old token-only knock. Cold
  start fails until both sides are updated. The machine extension protocol
  does not change.
- The machine clock and the hub clock must differ by 60 seconds or less. A
  larger difference makes every cold start fail. The stub journal then shows
  `timestamp outside the allowed window`.
- A knock that an attacker captures on the LAN can be replayed within the
  60-second window. A replay repeats the same spawn request, with the same
  name and kind. It cannot change the command, the path or the token. The stub
  keeps no list of used nonces.
- With the allow-list set, machines and phones must use the `wss://` URL
  through the proxy. A direct `ws://<hub-ip>:8787` connection is refused. The
  list must hold the address that the hub sees for the proxy. That is the
  proxy's address, not a phone's or a machine's address. Check the logged
  refusal address after a Docker or NAT change.
- TLS stops at the proxy. The hop from the proxy to the hub is still plain
  HTTP. Keep that hop on a network that only the proxy can reach.
- Session names keep quotes, `$` and other characters that were removed
  before. The name is still one argument and is never run as shell text.
