// Trigger Worker for x-bark-monitor (scheme 2).
// wrangler.toml needs: [[triggers]] crons = ["* * * * *"]
// Secrets: GH_PAT — fine-grained PAT, Actions: write, ONLY the
// x-bark-monitor repo. (The existing muse-gex-deploy PAT is scoped to
// gex-deploy and cannot dispatch this repo.)
// 2026-12-06 (B+A): poll.yml (fast group) every minute, poll-slow.yml
// (Aziz + four short sellers) on even UTC minutes — every 2 minutes.
export default {
  async scheduled(event, env, ctx) {
    // Diagnostic (2026-11-26): log a non-reversible fingerprint of the
    // token the Worker actually sees, so a wrong/old GH_PAT can be told
    // apart from the known-good one without ever printing the token.
    let fp = "none";
    let len = 0;
    try {
      const tok = String(env.GH_PAT || "");
      len = tok.length;
      if (tok) {
        const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(tok));
        fp = [...new Uint8Array(buf)].slice(0, 6).map((b) => b.toString(16).padStart(2, "0")).join("");
      }
    } catch (e) {
      fp = "hash-error";
    }
    const dispatch = async (workflow) => {
      const res = await fetch(
        `https://api.github.com/repos/terrencelo1/x-bark-monitor/actions/workflows/${workflow}/dispatches`,
        {
          method: "POST",
          headers: {
            Authorization: `Bearer ${env.GH_PAT}`,
            Accept: "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            // GitHub rejects API requests with no User-Agent (403).
            // Workers fetch sends none by default — this is the likely
            // cause of the 403, since the token itself is proven good
            // (token_fp matches the known-good PAT, token_len 93).
            "User-Agent": "x-bark-monitor-trigger",
          },
          body: JSON.stringify({ ref: "main" }),
        }
      );
      // 204 = dispatched. Anything else (401/403/404/422) means the PAT,
      // repo name, or workflow file is wrong — log it, do not retry blindly.
      if (res.status === 204) {
        console.log("dispatch:", workflow, res.status, "token_len:", len, "token_fp:", fp);
      } else {
        const body = (await res.text()).slice(0, 200);
        console.log("dispatch:", workflow, res.status, "token_len:", len, "token_fp:", fp, "body:", body);
      }
    };
    await dispatch("poll.yml");
    if (new Date().getUTCMinutes() % 2 === 0) {
      await dispatch("poll-slow.yml");
    }
  },
};
