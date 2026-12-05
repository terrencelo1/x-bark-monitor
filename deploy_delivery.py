#!/usr/bin/env python3
"""Create KV x-bark-state + deploy x-bark-delivery Worker.

- Creates the KV namespace (once; reuses the id saved locally).
- Generates WORKER_TOKEN locally if not saved yet (0600 file, NEVER
  pushed to the repo) and sets it as a Worker secret.
- Deploys workers/delivery/worker.js with AI + STATE bindings.
Bark keys are NOT set here — the user still has to provide them.
"""
import json
import os
import secrets
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.expanduser("~/workspace/custom-connectors/custom.cloudflare/bin"))
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
from dynamic_credentials import add_surrogate_to_request  # noqa: E402

API = "https://api.cloudflare.com/client/v4"
CREDENTIAL = "custom.cloudflare"
ALLOWED_HOSTS = ["api.cloudflare.com"]
ACCOUNT = "c3a445df2083653bb595a080480bcfac"
SCRIPT = "x-bark-delivery"
HOME = os.path.expanduser("~")
SECRET_DIR = os.path.join(HOME, "workspace/x-bark-monitor-secrets")
WORKER_FILE = os.path.join(HOME, "workspace/x-bark-monitor/workers/delivery/worker.js")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise RuntimeError("redirect refused")


OPENER = urllib.request.build_opener(NoRedirect())


def api_json(method, path, body=None, headers=None):
    data = None
    hdrs = dict(headers or {})
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(API + path, data=data, method=method, headers=hdrs)
    add_surrogate_to_request(req, CREDENTIAL, allowed_hosts=ALLOWED_HOSTS)
    try:
        with OPENER.open(req, timeout=120) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"Cloudflare API {method} {path} -> HTTP {exc.code}: {detail}")
    if not payload.get("success"):
        raise RuntimeError(
            f"Cloudflare API {method} {path} -> success=false: {json.dumps(payload.get('errors'))}"
        )
    return payload["result"]


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--discord-webhook-stdin", action="store_true",
                        help="also set DISCORD_WEBHOOK_URL secret: read the webhook "
                             "{id}/{token} suffix from stdin (Andrew Aziz Discord "
                             "push, added 2026-12-05). The suffix is never written "
                             "to a file and never printed.")
    opts = parser.parse_args()
    os.makedirs(SECRET_DIR, exist_ok=True)
    os.chmod(SECRET_DIR, 0o700)
    ns_file = os.path.join(SECRET_DIR, "kv_namespace_id.txt")
    token_file = os.path.join(SECRET_DIR, "WORKER_TOKEN.txt")

    # 1. KV namespace (create once, reuse id).
    if os.path.exists(ns_file):
        with open(ns_file) as fh:
            ns_id = fh.read().strip()
        print("reusing KV namespace:", ns_id)
    else:
        result = api_json("POST", f"/accounts/{ACCOUNT}/storage/kv/namespaces",
                          {"title": "x-bark-state"})
        ns_id = result["id"]
        with open(ns_file, "w") as fh:
            fh.write(ns_id + "\n")
        os.chmod(ns_file, 0o600)
        print("created KV namespace:", ns_id)

    # 2. WORKER_TOKEN (generate once, reuse).
    if os.path.exists(token_file):
        with open(token_file) as fh:
            token = fh.read().strip()
        print("reusing saved WORKER_TOKEN (not shown)")
    else:
        token = secrets.token_hex(24)
        with open(token_file, "w") as fh:
            fh.write(token + "\n")
        os.chmod(token_file, 0o600)
        print("generated WORKER_TOKEN and saved locally (0600)")

    # 3. Deploy the Worker with AI + STATE bindings.
    with open(WORKER_FILE, "rb") as fh:
        script_bytes = fh.read()
    bindings = [
        {"name": "AI", "type": "ai"},
        {"name": "STATE", "type": "kv_namespace", "namespace_id": ns_id},
    ]
    metadata = {
        "main_module": "worker.js",
        "compatibility_date": "2025-01-01",
        "compatibility_flags": [],
        "bindings": bindings,
    }
    boundary = "----cfworkersdeployboundary"
    parts = []
    parts.append(
        b"--" + boundary.encode() + b"\r\n"
        b'Content-Disposition: form-data; name="metadata"\r\n'
        b"Content-Type: application/json\r\n\r\n" + json.dumps(metadata).encode() + b"\r\n"
    )
    parts.append(
        b"--" + boundary.encode() + b"\r\n"
        b'Content-Disposition: form-data; name="worker.js"; filename="worker.js"\r\n'
        b"Content-Type: application/javascript+module\r\n\r\n" + script_bytes + b"\r\n"
    )
    parts.append(b"--" + boundary.encode() + b"--\r\n")
    body = b"".join(parts)
    req = urllib.request.Request(
        f"{API}/accounts/{ACCOUNT}/workers/scripts/{SCRIPT}",
        data=body, method="PUT",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    add_surrogate_to_request(req, CREDENTIAL, allowed_hosts=ALLOWED_HOSTS)
    try:
        with OPENER.open(req, timeout=120) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1000]
        raise RuntimeError(f"deploy -> HTTP {exc.code}: {detail}")
    if not payload.get("success"):
        raise RuntimeError(f"deploy -> success=false: {json.dumps(payload.get('errors'))}")
    print("deployed:", payload["result"].get("id") or SCRIPT)

    # 4. Set WORKER_TOKEN secret.
    api_json("PUT", f"/accounts/{ACCOUNT}/workers/scripts/{SCRIPT}/secrets",
             {"name": "WORKER_TOKEN", "text": token, "type": "secret_text"})
    print("WORKER_TOKEN secret set")
    # 5. Enable workers.dev: API-created scripts default to disabled
    # (GET subdomain returns enabled:false -> HTTP 404 error 1042).
    # Endpoint is POST, NOT PUT (PUT -> 405 "Method not allowed for
    # this authentication scheme" with an API Token).
    api_json("POST", f"/accounts/{ACCOUNT}/workers/scripts/{SCRIPT}/subdomain",
             {"enabled": True})
    print("workers.dev subdomain enabled")
    print("url: https://x-bark-delivery.terrencelochunming.workers.dev")

    # 6. DISCORD_WEBHOOK_URL (only with --discord-webhook-stdin): the
    # Andrew Aziz Discord route needs the same channel webhook the
    # watchlist-news-push Worker uses. Cloudflare never lets anyone read
    # a secret value back, so the {id}/{token} suffix must be pasted
    # again each time it is (re)set — same pattern as the 2026-12-03
    # news-push deploy. Read from stdin, build the full URL in memory,
    # never write it to a file, never print it.
    if opts.discord_webhook_stdin:
        suffix = sys.stdin.read().strip()
        if not suffix or "/" not in suffix or suffix.startswith("http"):
            raise RuntimeError("stdin must be the {id}/{token} suffix, not a full URL")
        webhook_url = "https://discord.com/api/webhooks/" + suffix
        print("read DISCORD_WEBHOOK_URL from stdin (not shown)")
        api_json("PUT", f"/accounts/{ACCOUNT}/workers/scripts/{SCRIPT}/secrets",
                 {"name": "DISCORD_WEBHOOK_URL", "text": webhook_url, "type": "secret_text"})
        print("DISCORD_WEBHOOK_URL secret set")


if __name__ == "__main__":
    main()
