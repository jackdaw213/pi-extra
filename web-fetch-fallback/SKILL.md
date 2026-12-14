---
name: web-fetch-fallback
description: "Fetch web pages that block the normal fetch path: 403s, CAPTCHA / Cloudflare challenge pages, login redirects, and error-page or near-empty extractions. Climb the ladder — normal fetch, then FlareSolverr on the homelab, then site mirrors, then the Arctic Shift Reddit archive API — using this skill's script. Trust the VERDICT line, not byte size."
---

# Web fetch fallback

Some sites serve bots a challenge page instead of content. Byte size does not prove success — a 258 KB Chrome error page is still an error page. Climb this ladder one rung at a time and stop at the first rung that returns real content.

## Rung 1 — normal fetch

Use `fetch_content` (or `web_extract`).

Done when: the text carries the page's actual content.

## Rung 2 — FlareSolverr on the homelab

```
python3 ~/.pi/agent/skills/web-fetch-fallback/scripts/flare_fetch.py "<url>"
```

The script accepts only http/https URLs to public hosts: it refuses LAN, loopback, and local names, checks each redirect, and withholds a page whose final URL is local. It POSTs `request.get` to FlareSolverr (arch-server, port 8191) and prints `VERDICT`, `SOURCE`, `FINAL_URL`, `CHARS`, then the extracted text. Flags: `--raw` to skip HTML extraction (JSON endpoints), `--max-chars N`, `--timeout S`.

Done when: `VERDICT: OK` and the text is the real page.

Scope of this rung: FlareSolverr solves Cloudflare-style JS challenges. Reddit's "Prove your humanity" wall and Redlib's "Gandalf" wall beat it — for those, go straight to rung 3.

## Rung 3 — mirrors and alternate frontends

Reddit serves the same threads through Redlib mirrors. Point the rung-2 script at a mirror and rotate until `VERDICT: OK`:

- `redlib.freedit.eu` — returned the full thread, verified 2026-11
- Rotation set, challenged or rate-limited at verification time: `redlib.catsarch.com`, `redlib.perennialte.ch`, `redlib.privacyredirect.com`, `red.artemislena.eu`

URL shape: `https://<instance>/r/<sub>/comments/<id>/`

Instances churn — when the list rots, search the web for `<site> alternative frontend` and refresh it. For non-Reddit sites: prefer the site's own API or an official alternate frontend first.

Done when: a mirror returns `VERDICT: OK`.

## Rung 4 — Arctic Shift Reddit archive API

When the mirrors fail for a Reddit thread, pull the archived thread from Arctic Shift, a Pushshift-style JSON archive of public Reddit data (`arctic-shift.photon-reddit.com/api`, docs: github.com/ArthurHeitmann/arctic_shift). It lags live Reddit and holds no deleted content.

Whole thread (post + comment tree) in one call:

```
python3 ~/.pi/agent/skills/web-fetch-fallback/scripts/flare_fetch.py --raw --max-chars 50000 \
  "https://arctic-shift.photon-reddit.com/api/comments/tree?link_id=<post_id>&limit=9999"
```

Arctic Shift serves no bot wall — `--direct` skips the FlareSolverr browser and returns clean JSON (through FlareSolverr, the JSON arrives inside an HTML `<pre>` shell). Other shapes:

- Post metadata only: `/api/posts/ids?ids=<id1>,<id2>` — comma-separated, up to 500 IDs; both `ei30r4` and `t3_ei30r4` forms work.
- Flat comment list: `/api/comments/search?link_id=<post_id>&limit=100`.
- Smaller payload: add `&fields=id,title,author,body,created_utc`.

Rate limit: back-to-back fast calls return HTTP 422 `"Timeout. Maybe slow down a bit"`. Space calls about a minute apart, batch IDs into one call, and on a 422 wait, then retry once — never hammer.

Done when: the JSON carries real post/comment fields (`title`, `body`, `author`).

## Rung 5 — report and stop

Every rung failed: report which sites blocked which rung, then stop. Repeat attempts harden anti-bot blocks.

## Challenge markers (what a fail looks like)

"Prove your humanity" · "Just a moment" · "Checking your browser" · "Enable JavaScript and cookies" · "Gandalf is checking your connection" · "unusual traffic" · "sign in to continue" · `old.reddit.com/login` redirects · Chrome network-error pages ("This site can't be reached", `ERR_..._PROTOCOL_ERROR`).

The script classifies these for you; when you read a page by hand, judge by these markers, never by response size.
