# pi-extra

My pi add-ons. One folder per extension, each self-contained;
`~/.pi/agent/extensions/` points at them.

- **clipboard-image/** — smart-paste the clipboard into pi: an image queues
  (count line above the editor), text inserts; Enter on an empty editor sends
  the queue. Includes the Konsole keytab that makes the SofleV2 hardware
  copy/paste keys work.
- **kde-agent/** — desktop and game control: the `desktop_script` tool (one plan
  per call), screenshots, the takeover gate, the Dynamic Island overlay, and the
  KDE agent daemon.
- **session-name/** — auto-names new sessions from the first message.
- **mods/** — install, update and undo Nexus game mods from a pi session (one
  `mods` tool, inactive until `/mods`). Plans first, installs after a confirm
  dialog, backs up and undoes.
- **team-solve/** — a saved SubagentWorkflow: one coding task, a small agent
  team, and a test run that decides the result.
- **web-fetch-fallback/** — skill for pages that block normal fetching (403s,
  CAPTCHA / Cloudflare challenges): a fetch ladder — normal fetch, FlareSolverr
  on the homelab, site mirrors, then the Arctic Shift Reddit archive — with a
  verdict-checked fetch script. `~/.pi/agent/skills/` points at it.

Install steps live in each folder's README.
