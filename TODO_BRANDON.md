# Your action list — EdgeStat (betting.bpleone.com)

_Last audited: 2026-05-29. The platform is self-sustaining and tracking accurate
data (see "Verified" at the bottom). Everything below needs YOU — it's gated on
accounts/credentials/console settings I can't (and shouldn't) touch. Ordered by
impact. You have Cloudflare + GitHub open, so it's grouped by console._

---

## ✅ 0. (DONE 2026-12-15) Board updates on time: the pacer workflow is live
You said yes on 12/15; `.github/workflows/pacer.yml` has run since 02:55 UTC and hands off to a
fresh copy every 5 hours (checked 07:56, 12:56, 17:57 UTC). Heartbeat and close-capture now fire on
the clock. Stop it any time: Actions -> Pacer -> Disable workflow. Option B below (Worker
dispatcher) is only needed if GitHub ever throttles the pacer. The history below is kept for context.

### (history) Make the board update on time: turn on the Worker dispatcher
**Why:** GitHub fires this repo's scheduled workflows about **three times a day** no matter
what the schedule says (heartbeat "every 2 hours" fired ~01:10, ~09:40, ~17:50 UTC on 11/10-11/13;
close-capture and alpha-lock-trigger never fired). So the board's DraftKings prices can be up to
8 hours old, the closing line is taken early, and the 11:00 ET Alpha lock lands whenever a run
happens. The `edgestat-live` Worker's cron is reliable; its code (staged on main, not deployed)
now dispatches the heartbeat every 15 min (9 AM-1 AM ET, hourly overnight) and close-capture
every 20 min (noon-midnight ET). It does nothing until the token below exists.

**Measured 11/17-11/23 (no local stopgap running):** GitHub started the four `alpha-lock-trigger` runs scheduled
for 10:07 AM-12:29 PM ET at **3:35-6:54 PM ET every day** (a 5-7 hour queue delay), so the Alpha list locked at
5:13 PM, 12:20 PM, 3:47 PM, 5:01 PM, 3:35 PM and 11:38 AM, and 11/23 not at all until a manual run at 12:11 PM.
12 of 33 closing prices were taken 1-5 hours before the start (now excluded from CLV as early closes). More
GitHub crons cannot fix a queue delay; a dispatcher outside GitHub (the Worker) can.

**Measured 11/15-12/9:** GitHub delivered **1 to 3 of the heartbeat's 12 scheduled runs a day** and about 2 of
close-capture's 36. The Alpha list locked at 5:50 PM (12/1), 3:59 PM (12/4), 4:50 PM (12/6) and 1:24 PM (12/9);
11/30 and 12/7 got no lock at all (no run after 11:00 AM ET); 52 of 144 closing prices were taken more than an
hour early and are excluded from CLV.

### Option A (new 12/9, no token, no Cloudflare): say "yes" to the pacer workflow
`tools/pacer.py` is written and tested (python/tests/test_pacer.py). It is a job that keeps time inside GitHub
Actions and dispatches the heartbeat (hourly at :05, 8 AM-2 AM ET) and close-capture (every 20 minutes,
11 AM-11:40 PM ET) with the repo's own built-in token, the same way `alpha-lock-trigger.yml` already does,
then starts a fresh copy of itself before GitHub's 6-hour job limit. It needs one file that the assistant was
not allowed to create on its own: `.github/workflows/pacer.yml`. Tell the assistant "yes, add the pacer
workflow" and it is live in one push.
- Cost: nothing (public repo). It does keep one GitHub runner busy around the clock, which GitHub's terms
  allow for a project's own automation but could, in principle, be throttled. That is the trade-off.
- Stop it any time: `gh workflow disable pacer.yml`

### Option B: the Cloudflare Worker dispatcher (outside GitHub, the most robust)
1. GitHub → your avatar → **Settings → Developer settings → Fine-grained tokens → Generate new token**.
   Repository access: **Only select repositories → bpleone-betting**. Permissions → Repository →
   **Actions: Read and write** (nothing else). Expiry: your choice.
2. Store it in the Worker (it prompts for the value; never paste it in chat):
```powershell
npx wrangler secret put GH_DISPATCH_TOKEN --config C:/Dev/bpleone-betting/cloudflare-worker/wrangler.toml
```
3. Deploy the Worker code:
```powershell
npx wrangler deploy --config C:/Dev/bpleone-betting/cloudflare-worker/wrangler.toml
```
4. Check: within 15 minutes the repo's Actions tab shows a "Continuous Heartbeat" run with the
   event **workflow_dispatch**, without anyone clicking.

To turn it off: `npx wrangler secret delete GH_DISPATCH_TOKEN --config C:/Dev/bpleone-betting/cloudflare-worker/wrangler.toml`.

---

## 🔴 1. GitHub — fix HTTPS on betting.bpleone.com  (highest impact)
The site currently only loads over **http://** — `https://betting.bpleone.com`
throws a cert error. GitHub Pages is stuck on its default cert and never issued
one for the custom domain (DNS is correct, so it's a stuck provisioning request).

**Do this:** GitHub → repo **Settings → Pages → Custom domain**
1. Delete `betting.bpleone.com`, click **Save**.
2. Wait ~1 minute, re-type `betting.bpleone.com`, **Save** again. This re-fires
   the Let's Encrypt request.
3. Wait for "DNS check successful" + the cert to issue (minutes–24h).
4. Once issued, tick **Enforce HTTPS**.

## 🔴 2. Cloudflare — keep the DNS record "DNS only" (supports #1)
Cloudflare → **DNS** → the `betting` CNAME (→ `keyvaniath.github.io`).
- Make sure the cloud icon is **grey (DNS only)**, NOT orange (Proxied).
  GitHub Pages cannot issue SSL through Cloudflare's proxy.
- (It currently resolves straight to GitHub's IPs, so it's probably already grey
  — just confirm while you're in there.)

---

## 🟡 3. Supabase — turn on free customer logins  (~3 min, optional but ready)
The login system is built and live; it just needs a provider connected.
1. Create a free project at <https://supabase.com> (no card).
2. Settings → API: copy **Project URL** + **anon public** key.
3. Paste both into `js/auth-config.js`, commit/push.
4. Supabase → Authentication → Providers: enable **Email** (magic link).
5. Authentication → URL Configuration → add `https://betting.bpleone.com/account.html`.

Full walkthrough: `AUTH_SETUP.md`. Cost: $0 (50k users free).

---

## ⚪ 4. Optional boosts (not required — site works without these)
- **GitHub → Settings → Secrets → `ODDS_API_KEY`**: renew at the-odds-api.com and
  update the secret for DraftKings-canonical lines. The Bovada fallback already
  serves real odds, so this is a nice-to-have, not a fix.
- **Cloudflare Worker (sub-minute live scores):** the repo has `cloudflare-worker/`.
  `npm i -g wrangler && cd cloudflare-worker && wrangler login && wrangler deploy`
  (free tier). Then set GitHub secret `EDGESTAT_WORKER_URL` to the deployed URL.
  Enables 1-minute live in-game updates + saved-model-override sync. Optional.
- **Re-enable `live-games` cron:** it was disabled to save Actions minutes, but the
  repo is **public = unlimited minutes**, so you can turn its cron back on for free
  if you want GitHub-side live polling. (The Worker above is the better path.)

---

## ✅ Verified self-sustaining + accurate (no action needed)
- **Automation runs itself:** daily-pipeline (6AM+6PM ET), heartbeat (every 2h,
  settles picks + self-learns), training-loop (every 3h), watchdog (every 4h).
  During this audit the **watchdog auto-detected a stale pipeline and re-triggered
  it with zero input** — self-healing confirmed.
- **No quota risk:** public repo → unlimited GitHub Actions minutes. The old
  "90% of 2,000 min" worry only applies to private repos.
- **Accurate data:** 2,261 real settled picks (graded vs box scores), 28 non-zero
  CLV captures (open/close lifecycle), learning quality STRONG, freshness ~60% and
  climbing, no fabricated numbers (synthetic backtest removed), honest data-integrity
  pages live.
- **Deploys itself:** every push auto-builds GitHub Pages (~30s).
