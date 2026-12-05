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

User IDs: resolved live each run via get_user_by_screen_name (no
hard-coded guess). Fallback IDs below are the IDInfo lookups of
2026-11-26: unusual_whales 1200616796295847936 (joined 2019-11-30),
Cheddarflow 1004137473679679488 (joined 2018-06-05).
"""
import asyncio
import json
import os
import re
import urllib.request
from datetime import datetime, timedelta, timezone

HANDLES = [
    {"label": "Unusual Whales", "screen_name": "unusual_whales", "fallback_id": "1200616796295847936"},
    {"label": "Cheddarflow", "screen_name": "Cheddarflow", "fallback_id": "1004137473679679488"},
    # Walter Bloomberg (@DeItaone, ~53 posts/day) added 2026-11-27.
    # User ID resolved live 2026-11-27: 2704294333.
    {"label": "Walter Bloomberg", "screen_name": "DeItaone", "fallback_id": "2704294333"},
    # Andrew Aziz (@BearBullTraders, day trader, author of "Mastering
    # Trading Psychology") added 2026-12-05 — Discord push only, NOT Bark.
    # User ID 900886328274898944 resolved 2026-12-05 via fxtwitter
    # (profile: 123,797 followers, joined Aug 2017, matches the screenshot).
    {"label": "Andrew Aziz", "screen_name": "BearBullTraders", "fallback_id": "900886328274898944"},
    # Four short sellers added 2026-12-06 — Bark push (same as the flow
    # accounts). All IDs resolved 2026-12-06 via fxtwitter, except Muddy
    # Waters (fxtwitter 404'd twice; resolved via live browser, same JSON).
    # Hunterbrook is @hntrbrkmedia — @Hunterbrook is a squatted handle
    # (Sandra Brewster, 4 followers, 0 tweets) and @HunterbrookMedia does
    # not exist. Their posts are rare (a few per week each), so the added
    # KV/translation load is negligible; the cost is 4 more poll calls/min.
    {"label": "Muddy Waters Research", "screen_name": "muddywatersre", "fallback_id": "168679374"},
    {"label": "Citron Research", "screen_name": "CitronResearch", "fallback_id": "236953420"},
    {"label": "Kerrisdale Capital", "screen_name": "KerrisdaleCap", "fallback_id": "486139568"},
    {"label": "Hunterbrook", "screen_name": "hntrbrkmedia", "fallback_id": "1722264444322111488"},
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

    payload = {"tweets": []}
    for h in HANDLES:
        try:
            user_id = await resolve_user_id(client, h)
            if not user_id:
                continue
            items = await fetch_latest(client, user_id)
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
