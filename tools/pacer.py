"""EdgeStat's wall-clock scheduler (2026-12-09). NOT ACTIVE YET: it runs once Brandon approves the workflow
file .github/workflows/pacer.yml (TODO_BRANDON.md section 0). Until then this is tested code and nothing calls it.

Why: GitHub's cron delivered 1-3 of the heartbeat's 12 scheduled runs a day and about 2 of close-capture's
36 (measured 11/15-12/9). The Alpha list locked hours late on most days, three days got no lock at all, and
52 of 144 closing prices were taken more than an hour before the start.

How: one job keeps time itself. Every 30 seconds it asks which slots are due in Eastern Time and dispatches
any workflow that has no run created since its slot began (so a slot is never fired twice, whoever fires it).
A GitHub job may run 6 hours, so after RUN_MINUTES it dispatches a fresh copy of itself and exits.

  heartbeat      hourly at :05, 8:05 AM - 2:05 AM ET  (11:05 AM is the Alpha lock, 5:05 PM the NBA lean gate,
                                                       after midnight grades the late games)
  close-capture  every 20 minutes, 11:00 AM - 11:40 PM ET

Stop it:  gh workflow disable pacer.yml   (cancelling one run is not enough: the cron safety net restarts it)
Preview:  python tools/pacer.py --plan            what is due right now
          python tools/pacer.py --plan 2026-12-13T12:41   what is due at that Eastern time
"""
import datetime as dt
import json
import os
import subprocess
import sys
import time
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
UTC = dt.timezone.utc
HEARTBEAT, CLOSE, PACER = "continuous-heartbeat.yml", "close-capture.yml", "pacer.yml"
HB_HOURS = set(range(8, 24)) | {0, 1, 2}     # ET hours with a heartbeat at :05
HB_MINUTE = 5
CC_FIRST_HOUR, CC_LAST = 11, (23, 40)        # close-capture slots, ET, every CC_EVERY minutes
CC_EVERY = 20
RUN_MINUTES = int(os.environ.get("PACER_MINUTES", "300"))
ACTIVE = {"in_progress", "queued", "pending", "requested", "waiting"}


def slots(now_et):
    """Slots due at now_et (an aware Eastern datetime): [(workflow, slot_start, label)]."""
    out, h, m = [], now_et.hour, now_et.minute
    if h in HB_HOURS and m >= HB_MINUTE:
        out.append((HEARTBEAT, now_et.replace(minute=HB_MINUTE, second=0, microsecond=0), "heartbeat"))
    sm = m - m % CC_EVERY
    if h >= CC_FIRST_HOUR and (h, sm) <= CC_LAST:
        out.append((CLOSE, now_et.replace(minute=sm, second=0, microsecond=0), "close-capture"))
    return out


def needs_run(slot_start, latest_created):
    """True when no run of the workflow was created at or after the slot began.
    latest_created: ISO UTC string of the newest run ("2026-12-10T00:47:11Z") or None."""
    if not latest_created:
        return True
    try:
        created = dt.datetime.fromisoformat(str(latest_created).replace("Z", "+00:00"))
    except ValueError:
        return True
    return created < slot_start.astimezone(UTC)


def should_yield(my_id, active_ids, predecessor=None):
    """Two pacers must never run side by side. The older run (lower id) keeps going; a newer one yields,
    except to the predecessor that started it, which is on its way out."""
    return any(i < my_id for i in active_ids if i != my_id and i != predecessor)


# ------------------------------------------------------------------ GitHub ----
def gh(*args):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:300])
    return r.stdout


def latest_created(workflow):
    rows = json.loads(gh("run", "list", "--workflow", workflow, "--limit", "1", "--json", "createdAt") or "[]")
    return rows[0]["createdAt"] if rows else None


def active_pacers():
    rows = json.loads(gh("run", "list", "--workflow", PACER, "--limit", "20", "--json", "databaseId,status") or "[]")
    return [int(r["databaseId"]) for r in rows if r.get("status") in ACTIVE]


def log(msg):
    print(f"{dt.datetime.now(ET):%m/%d %I:%M:%S %p} ET  {msg}", flush=True)


def tick(done, now_et=None):
    now_et = now_et or dt.datetime.now(ET)
    for workflow, start, label in slots(now_et):
        key = (workflow, start.isoformat())
        if key in done:
            continue
        try:
            if needs_run(start, latest_created(workflow)):
                gh("workflow", "run", workflow, "--ref", "main")
                log(f"dispatched {label} for the {start:%I:%M %p} slot")
            else:
                log(f"{label} {start:%I:%M %p} slot already has a run")
            done.add(key)
        except Exception as e:      # never die on one failed call: retry on the next tick
            log(f"{label} {start:%I:%M %p}: {e} (will retry)")


def main():
    my_id = int(os.environ.get("GITHUB_RUN_ID") or 0)
    predecessor = int(os.environ.get("PACER_PREDECESSOR") or 0) or None
    for attempt in range(4):        # a short-lived duplicate clears within a minute: look again before yielding
        try:
            if not should_yield(my_id, active_pacers(), predecessor):
                break
        except Exception as e:
            log(f"could not list pacer runs: {e}")
            break
        if attempt == 3:
            log("another pacer is already keeping time; this run yields")
            return 0
        time.sleep(45)
    started, done = time.time(), set()
    log(f"pacer {my_id} keeping time for {RUN_MINUTES} minutes (after run {predecessor})")
    while time.time() - started < RUN_MINUTES * 60:
        try:
            tick(done)
        except Exception as e:
            log(f"tick failed: {e}")
        time.sleep(30)
    for attempt in range(5):        # hand off; the successor ignores this run while it winds down
        try:
            gh("workflow", "run", PACER, "--ref", "main", "-f", f"predecessor={my_id}")
            log("handed off to a fresh pacer run")
            return 0
        except Exception as e:
            log(f"handoff failed: {e}")
            time.sleep(30)
    return 1


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--plan":
        when = dt.datetime.fromisoformat(sys.argv[2]).replace(tzinfo=ET) if len(sys.argv) > 2 else dt.datetime.now(ET)
        print(f"at {when:%Y-%m-%d %I:%M %p} ET:")
        for wf, start, label in slots(when) or [("-", when, "nothing due")]:
            print(f"  {label:14} slot {start:%I:%M %p} ET = {start.astimezone(UTC):%H:%M} UTC  ({wf})")
        sys.exit(0)
    sys.exit(main())
