# cache-warm

Overrides Pi's idle prompt-cache warming decision, so pauses longer than the
5-minute Anthropic cache lifetime do not re-bill the whole prompt.

## Why

Pi warms an idle cache only when `0.15 × missCost − warmCost ≥ $0.05`. It
assumes a 15% chance that you return in time. With Opus 5.5 prices, that
skips idle warming for every prompt smaller than about 96K tokens.

## What it does

It answers Pi's `cache_warming_decision` event (Pi sends it before each
refresh, about every 4.5 minutes):

| Situation | Answer |
|---|---|
| Prompt ≥ `CACHE_WARM_MIN_TOKENS`, session active within the limit | `warm` |
| Session quiet longer than the limit | `stop` (no more warms until the next request) |
| Small prompt, or model without a cache lifetime | no answer (Pi decides) |

The limit depends on the session state:

- **Idle** (no agent turn, tool, or subagent runs): `CACHE_WARM_IDLE_MIN`, default 20 minutes after the last activity.
- **Busy** (an agent turn, a tool, or a background subagent runs): `CACHE_WARM_BUSY_MIN`, default 60 minutes after the last activity.

Pi's hard limits still apply on top. Pi stops 30 minutes after the last request
when the agent is settled (also while background subagents run), and 60 minutes
after it during a run. An extension cannot extend them.

Cost example (Opus 5.5, 71K-token prompt): one warm costs $0.014, a full
20-minute idle window costs about $0.06, and one miss costs $0.34.

## Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `CACHE_WARM_MIN_TOKENS` | `20000` | Smallest prompt that gets a forced warm |
| `CACHE_WARM_IDLE_MIN` | `20` | Idle limit in minutes |
| `CACHE_WARM_BUSY_MIN` | `60` | Busy limit in minutes |
| `CACHE_WARM_LONG_RETENTION` | off | `1` sets `PI_CACHE_RETENTION=long` (1-hour cache, writes cost 2× input instead of 1.25×) |
| `CACHE_WARM_LOG` | on | `0` turns off the decision log |

## Log

One JSON line per decision, agent settle, and subagent start/end in
`~/.cache/pi-cache-warm/<sessionId>.jsonl`. `pi` is Pi's decision, `ours` is
the answer from this extension.

## Install

`~/.pi/agent/extensions/cache-warm` is a symlink to this folder. Run `/reload`
or start a new session after a change.

## Test

```sh
node --test policy.test.ts
```
