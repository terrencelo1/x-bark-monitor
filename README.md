# x-bark-monitor

Free X → Bark monitor: polls @unusual_whales, @Cheddarflow,
@DeItaone (Walter Bloomberg) and four short sellers — @muddywatersre
(Muddy Waters Research), @CitronResearch, @KerrisdaleCap and
@hntrbrkmedia (Hunterbrook), added 2026-12-06 — every minute,
translates to Simplified Chinese, pushes to Bark (iPhone + iPad).
@BearBullTraders (Andrew Aziz, added 2026-12-05) is polled the same
way but pushed to Discord instead of Bark — same channel as the
watchlist-news push, via the `DISCORD_WEBHOOK_URL` secret on the
delivery Worker. Traditional Chinese (HK) conversion after translation:
Andrew Aziz's Discord posts (user asked 2026-12-05) and the four short
sellers' Bark posts (user asked 2026-12-06); Unusual Whales, Cheddarflow
and Walter Bloomberg stay Simplified.

Chain: Cloudflare Worker cron `* * * * *` → `workflow_dispatch` → GitHub
Actions (public repo, unlimited standard-runner minutes) → `poll.py` with
twifork → POST to the translate+Bark Worker → Bark.

## Why public repo + Worker trigger (not schedule)

- Public repos: standard runners free, no minute cap. Private: 2,000 min/mo.
  1,440 runs/day × 1 min = 1,440 min/day — private is exhausted in ~2 days.
- GitHub `schedule:` cron is unreliable (observed hours apart) and has a
  5-min floor. The Worker is the clock; the workflow is dispatch-only.
- No Oracle VM, no Fly.io (no free tier), no RSSHub on Workers free
  (3 MB size limit). Nothing here costs money.

## Secrets (never in code or logs)

GitHub Secrets for this repo:

- `X_AUTH_TOKEN`, `X_CT0` — spare/burner X account cookies ONLY, never the
  main account. Export from Mac Chrome: right-click → Inspect →
  Application → Cookies → x.com.
- `WORKER_URL` — translate+Bark Worker `/ingest` URL.
- `WORKER_TOKEN` — shared token the Worker checks on `/ingest`.

Cloudflare Worker trigger secrets:

- `GH_PAT` — fine-grained PAT, Actions: write, ONLY this repo.

Bark keys (22-char, iPhone + iPad) live in the delivery Worker, never here.

## Files

- `.github/workflows/poll.yml` — dispatch-only, concurrency group `poll`,
  timeout 3 min, pip cache on.
- `poll.py` — fetch latest 10 tweets per handle via twifork
  `get_user_tweets`, oldest-first, POST candidates to `WORKER_URL`.
  User IDs are resolved live via `get_user_by_screen_name`; fallbacks are
  unusual_whales 1200616796295847936, Cheddarflow 1004137473679679488 (IDInfo, 2026-11-26),
  DeItaone 2704294333 (2026-11-27), BearBullTraders 900886328274898944 (fxtwitter, 2026-12-05),
  muddywatersre 168679374, CitronResearch 236953420, KerrisdaleCap 486139568,
  hntrbrkmedia 1722264444322111488 (fxtwitter / live browser, 2026-12-06).
- `requirements.txt` — `twifork[impersonate]`
- `workers/trigger/` — Cloudflare Worker, one dispatch per minute.
- `workers/delivery/` — translate+Bark Worker (KV dedupe, Workers AI
  llama-3.1-8b-instruct-fp8-fast, same glossary / billion guard /
  TRIM LOSSES guard as tg-firstsquawk-translate).
- `.github/workflows/keepalive.yml` — weekly empty commit so the repo
  is never 60 days inactive.
- `fetch_one.py` + `.github/workflows/fetch-one.yml` — one-off read of
  any single tweet by ID, for when the cloud browser is 403-blocked
  on x.com (persistent since 2026-11-21). Put `{"tweet_id": "..."}` in
  `fetch_request.json`, push it, dispatch `fetch-one.yml`; the run log
  prints the tweet JSON between FETCH_ONE_BEGIN / FETCH_ONE_END
  (text, author, created_at, counts, media + video mp4 stream URLs).
  Same spare-account X_AUTH_TOKEN / X_CT0 secrets as poll.py. First
  verified run 45782955489 (2026-11-26).

## Latency budget (expected)

Worker trigger 0s + Actions queue/boot 20-30s + pip (cached) ~5s
+ twifork fetch 2-3s + translate 1-2s + Bark 1s = ~30-35s avg, ~60-70s worst.

## Risks

- X changes GraphQL every 2-4 weeks → upgrade twifork + re-export cookies.
- Cookie stale → `is_logged_in()` false → poll.py exits non-zero; check the run log.
- Rate limit: `get_user_tweets` 50 / 15 min per account. Since 2026-12-06
  (user chose B+A): the poller uses the verified fallback IDs directly
  and only resolves live if a fetch fails, so the resolve call is gone
  from the normal path; the fast group (Unusual Whales, Cheddarflow,
  Walter Bloomberg) polls every minute via `poll.yml`, the slow group
  (Andrew Aziz + four short sellers) every 2 minutes via `poll-slow.yml`
  (trigger Worker dispatches it on even UTC minutes). Total is now
  3×60 + 5×30 = 330 calls/hr, down from 960/hr — still over the 200/hr
  paper budget, but the 3-handle setup (180/hr) ran clean since
  2026-11-27 and the 8-handle setup ran clean since 2026-12-06, so the
  paper figure is conservative. A failed poll is graceful anyway (the
  next minute's latest-10 fetch recovers missed tweets inside the 3h
  staleness window). Watch the Actions logs; if rate-limit errors appear,
  the next step is a slower cadence for the slow group.
