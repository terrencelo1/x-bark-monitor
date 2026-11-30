"""One-off KOL timeline check for the morning brief (read-only).

Fetches the latest tweets for the 4 named KOLs (+ QullamaggieHQ fan
account) via twifork with the spare-account cookies already in repo
Secrets. Prints JSON between KOL_CHECK_BEGIN / KOL_CHECK_END in the
run log. No Worker call, no Bark push, no state. Reuses the twifork
pattern from poll.py.
"""
import asyncio
import json
import os

HANDLES = [
    {"label": "qullamaggie", "screen_name": "Qullamaggie"},
    {"label": "QullamaggieHQ", "screen_name": "QullamaggieHQ"},
    {"label": "Martin Luk", "screen_name": "martinlukkt"},
    {"label": "trader goku", "screen_name": "tradergoku"},
    {"label": "serenity", "screen_name": "aleabitoreddit"},
]

MAX_PER_HANDLE = 10


async def fetch_latest(client, user_id):
    tweets = await client.get_user_tweets(user_id, "Tweets")
    out = []
    for t in list(tweets)[:MAX_PER_HANDLE]:
        rt = getattr(t, "retweeted_tweet", None)
        out.append({
            "id": str(t.id),
            "text": t.text,
            "created_at": str(getattr(t, "created_at", "")),
            "url": f"https://x.com/i/status/{t.id}",
            "is_retweet": rt is not None,
            "retweeted_author": getattr(getattr(rt, "user", None), "screen_name", None) if rt is not None else None,
        })
    return out


async def main():
    from twikit import Client  # twifork installs as `twikit`

    client = Client("en-US", impersonate="chrome124")
    client.set_cookies({
        "auth_token": os.environ["X_AUTH_TOKEN"],
        "ct0": os.environ["X_CT0"],
    })
    if not await client.is_logged_in():
        raise SystemExit("Cookies stale - re-export auth_token + ct0.")

    result = {"accounts": []}
    for h in HANDLES:
        entry = {"label": h["label"], "screen_name": h["screen_name"], "tweets": [], "error": None}
        try:
            user = await client.get_user_by_screen_name(h["screen_name"])
            entry["user_id"] = str(user.id)
            entry["tweets"] = await fetch_latest(client, str(user.id))
        except Exception as e:  # noqa: BLE001
            entry["error"] = repr(e)
        result["accounts"].append(entry)

    print("KOL_CHECK_BEGIN")
    print(json.dumps(result, ensure_ascii=False))
    print("KOL_CHECK_END")


if __name__ == "__main__":
    asyncio.run(main())
