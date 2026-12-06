"""Poller for x-bark-monitor (scheme 2).

Fetches the latest tweets for Unusual Whales + Cheddarflow + Walter Bloomberg
+ Andrew Aziz + four short sellers (Muddy Waters, Citron, Kerrisdale,
Hunterbrook — added 2026-12-06) via twifork and POSTs candidates to the
translate+push Worker. The Worker owns dedupe (KV, only writes on new
posts), translation, and the push — Bark for all handles except Andrew
Aziz, who goes to Discord (added 2026-12-05 at the user's request).
This script does NOT push directly and does NOT store state locally,
because every Actions run is a fresh machine.

Secrets (env, from GitHub Secrets — never commit real values):
  X_AUTH_TOKEN, X_CT0 — spare/burner X account cookies ONLY, never the
  main account.
  WORKER_URL, WORKER_TOKEN — translate+Bark Worker /ingest endpoint.

User IDs: the fallback IDs below are used directly (2026-12-06, user
chose B+A) — X user IDs never change, and all 8 were verified live in
the 2026-12-06 run log, so the per-minute get_user_by_screen_name call
is skipped. resolve_user_id still runs as a retry path: if a fetch with
the fallback ID fails (and it is not a rate-limit error), the ID is
resolved live and the fetch retried once. Handles without a fallback
still resolve live first.

Groups (POLL_GROUP env, default "all"): "fast" — Unusual Whales,
Cheddarflow, Walter Bloomberg — polled every minute by poll.yml;
"slow" — Andrew Aziz + the four short sellers — polled every 2 minutes
by poll-slow.yml (they post rarely; at most ~1 extra minute of delay).
The Cloudflare trigger Worker dispatches poll.yml every minute and
poll-slow.yml on even UTC minutes. Manual runs with no env poll all 8.
"""
import asyncio
import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone

HANDLES = [
    {"label": "Unusual Whales", "screen_name": "unusual_whales", "fallback_id": "1200616796295847936", "group": "fast"},
    {"label": "Cheddarflow", "screen_name": "Cheddarflow", "fallback_id": "1004137473679679488", "group": "fast"},
    # Walter Bloomberg (@DeItaone, ~53 posts/day) added 2026-11-27.
    # User ID resolved live 2026-11-27: 2704294333.
    {"label": "Walter Bloomberg", "screen_name": "DeItaone", "fallback_id": "2704294333", "group": "fast"},
    # Andrew Aziz (@BearBullTraders, day trader, author of "Mastering
    # Trading Psychology") added 2026-12-05 — Discord push only, NOT Bark.
    # User ID 900886328274898944 resolved 2026-12-05 via fxtwitter
    # (profile: 123,797 followers, joined Aug 2017, matches the screenshot).
    {"label": "Andrew Aziz", "screen_name": "BearBullTraders", "fallback_id": "900886328274898944", "group": "slow"},
    # Four short sellers added 2026-12-06 — Bark push (same as the flow
    # accounts). All IDs resolved 2026-12-06 via fxtwitter, except Muddy
    # Waters (fxtwitter 404'd twice; resolved via live browser, same JSON).
    # Hunterbrook is @hntrbrkmedia — @Hunterbrook is a squatted handle
    # (Sandra Brewster, 4 followers, 0 tweets) and @HunterbrookMedia does
    # not exist. Their posts are rare (a few per week each), so the added
    # KV/translation load is negligible; the cost is 4 more poll calls/min.
    {"label": "Muddy Waters Research", "screen_name": "muddywatersre", "fallback_id": "168679374", "group": "slow"},
    {"label": "Citron Research", "screen_name": "CitronResearch", "fallback_id": "236953420", "group": "slow"},
    {"label": "Kerrisdale Capital", "screen_name": "KerrisdaleCap", "fallback_id": "486139568", "group": "slow"},
    {"label": "Hunterbrook", "screen_name": "hntrbrkmedia", "fallback_id": "1722264444322111488", "group": "slow"},
]

MAX_PER_HANDLE = 10

# Stale tweets must not be pushed (user 2026-11-26): a Nov 23 tweet was
# pushed on Nov 26 ~7:00am SGT because the account resurfaced it (retweet
# / new link post on the same story) and it re-entered the latest-10 fetch
# with its original id — the dedup had never seen it, so it went out as
# if it were breaking news. The poll runs every minute, so anything older
# than this is a resurface, not fresh news. Fail open: if created_at is
# missing or unparseable, keep the tweet (do not drop on a parse bug).
MAX_AGE_HOURS = 3

def is_stale(created_at):
    if not created_at:
        return False
    dt = None
    s = str(created_at).strip()
    # twifork's tweet.created_at is X's legacy string, e.g.
    # "Sun Nov 23 15:13:00 +0000 2026" — fromisoformat CANNOT parse it
    # (that is why the first version of this guard never fired).
    for fmt in ("%a %b %d %H:%M:%S %z %Y",):
        try:
            dt = datetime.strptime(s, fmt)
            break
        except ValueError:
            continue
    if dt is None:
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - dt
    return age > timedelta(hours=MAX_AGE_HOURS)

# Promo posts from either handle (sales / discount codes / sign-up pushes)
# are not pushed (user 2026-11-26: Unusual Whales first, Cheddarflow added
# later the same day). Flow posts mention tickers, strikes and
# premium dollar amounts, so the patterns below only match marketing
# language — "premium" alone is NOT a promo signal (it is an options term).
PROMO_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\b\d+\s*%\s*off\b",          # 50% off
        r"\bblack friday\b",
        r"\bcyber monday\b",
        r"\bpromo\b",
        r"\buse code\b",
        r"\bdiscount code\b",
        r"\bdiscount\b",
        r"\bsubscribe\b",
        r"\bsign\s?up\b",
        r"\bgiveaway\b",
        r"\bfree trial\b",
        r"\blimited time\b",
        r"\bjoin (unusual whales|cheddarflow|bear bull|us)\b",
        r"\bflash sale\b",
        r"\bon sale\b",
        # Andrew Aziz (@BearBullTraders) promos (added 2026-12-05): his
        # feed mixes trade recaps with book / course / Discord funnels.
        # A market post never links his own site or a Discord invite.
        r"\bjoin bear bull\b",
        r"\bdiscord\.com/invite\b",
        r"\bbearbulltraders\.com\b",
        r"\bmy (new )?book\b",
        r"\bgrab your copy\b",
        r"\bfree\b.{0,25}\b(class|webinar|workshop|course)\b",
    ]
]


def is_promo(text):
    return any(p.search(text or "") for p in PROMO_PATTERNS)


async def resolve_user_id(client, handle):
    try:
        user = await client.get_user_by_screen_name(handle["screen_name"])
        uid = str(user.id)
        print(f"resolved {handle['screen_name']} -> {uid}")
        return uid
    except Exception as e:  # noqa: BLE001 — fall back to the verified ID
        fb = handle.get("fallback_id")
        if fb:
            print(f"resolve failed for {handle['screen_name']}: {e!r}; using fallback {fb}")
            return fb
        print(f"resolve failed for {handle['screen_name']}: {e!r}; no fallback, skipping handle")
        return None


def _is_rate_limit(exc):
    # A retry after a rate-limit error would just burn another call
    # against the same limit, so the caller must not retry those.
    name = type(exc).__name__
    return "TooManyRequests" in name or "429" in str(exc)


async def fetch_for_handle(client, handle):
    # B (2026-12-06): use the verified fallback ID directly — one call
    # per handle instead of two. Live resolution runs only as a retry
    # path when the fallback fetch fails for a non-rate-limit reason
    # (e.g. the ID stopped working); handles with no fallback still
    # resolve live first, as before.
    fb = handle.get("fallback_id")
    if fb:
        print(f"using fallback id {handle['screen_name']} -> {fb}")
        try:
            return await fetch_latest(client, fb)
        except Exception as e:  # noqa: BLE001 — retry path below
            if _is_rate_limit(e):
                raise
            print(f"fallback fetch failed for {handle['label']}: {e!r}; resolving live and retrying once")
            uid = await resolve_user_id(client, handle)
            if not uid:
                return []
            return await fetch_latest(client, uid)
    uid = await resolve_user_id(client, handle)
    if not uid:
        return []
    return await fetch_latest(client, uid)


async def fetch_latest(client, user_id):
    tweets = await client.get_user_tweets(user_id, "Tweets")
    out = []
    for t in list(tweets)[:MAX_PER_HANDLE]:
        # Retweets are NOT new posts: get_user_tweets("Tweets") returns
        # them with a fresh id + created_at (the retweet time) but the
        # original's text. Pushing one re-sends content already delivered
        # (2026-11-26: Cheddarflow retweeted its own 7:21am $SPY post at
        # 9:31am; the retweet id decoded to 9:31am and went out as if it
        # were a new post). Skip them; the original was already pushed.
        is_retweet = getattr(t, "retweeted_tweet", None) is not None
        out.append({
            "id": str(t.id),
            "text": t.text,
            "created_at": str(getattr(t, "created_at", "")),
            "url": f"https://x.com/i/status/{t.id}",
            "is_retweet": is_retweet,
        })
    # oldest first so the Worker pushes in chronological order
    return list(reversed(out))


async def main():
    from twikit import Client  # twifork installs as `twikit`

    client = Client("en-US", impersonate="chrome124")
    client.set_cookies({
        "auth_token": os.environ["X_AUTH_TOKEN"],
        "ct0": os.environ["X_CT0"],
    })
    if not await client.is_logged_in():
        raise SystemExit("Cookies stale - re-export auth_token + ct0.")

    group = os.environ.get("POLL_GROUP", "all")
    handles = [h for h in HANDLES if group == "all" or h.get("group", "fast") == group]
    print(f"poll group: {group} ({len(handles)} handles)")
    payload = {"tweets": []}
    for h in handles:
        try:
            items = await fetch_for_handle(client, h)
        except Exception as e:  # noqa: BLE001 — one handle failing must not kill the other
            print(f"fetch failed for {h['label']}: {e!r}")
            continue
        for it in items:
            if it.get("is_retweet"):
                print(f"skipped retweet {h['label']} {it['id']}: retweet of an earlier post")
                continue
            if is_stale(it.get("created_at", "")):
                print(f"skipped stale {h['label']} {it['id']}: created_at={it.get('created_at', '')!r}")
                continue
            if is_promo(it.get("text", "")):
                print(f"skipped promo {h['label']} {it['id']}: {it.get('text', '')[:80]!r}")
                continue
            it.pop("is_retweet", None)
            payload["tweets"].append({**it, "source": h["label"]})

    if not payload["tweets"]:
        print("no candidates")
        return
    req = urllib.request.Request(
        os.environ["WORKER_URL"],
        data=json.dumps(payload).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {os.environ['WORKER_TOKEN']}",
            # workers.dev edge returns 1010 for the default Python-urllib UA
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        print("worker:", resp.status, resp.read().decode()[:500])


if __name__ == "__main__":
    asyncio.run(main())
