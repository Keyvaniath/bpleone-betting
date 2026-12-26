"""
One-time restatement (2026-12-26 audit): NHL picks graded off the wrong game, across the whole season.

PR #65 makes the NHL grader read only the box row ON the pick date (all_picks_tracker._pick_day_row; the day
before only for legacy UTC-dated picks before _NHL_ET_DATED_FROM) and only the final ON the pick date
(_find_nhl_game). Its own re-grade pass (_regrade_nhl_wrong_game) only reaches the ~5 days of box scores the repo
keeps, so it corrects 3 picks. This script corrects the rest of the season (139 picks), from evidence rebuilt out
of the git history of data/nhl_player_gamelogs.json and data/nhl_historical.json and listed in
tools/restate_nhl_season_evidence.json (game, stat value, old -> new, and the official NHL boxscore check).

  regrade (87): the pick-date game decides the result (82 skater props graded the evening of the game, before that
                night's box score existed, off the player's previous game; 4 puck lines / moneylines matched to
                another game within two days; 1 3rd-period total graded off an in-progress box score).
  void    (52): no action. 34 skater props whose player did not play the pick's game (graded off the player's
                previous or next game); 15 early-season props written during the Sept 22 - Oct 22 outage for a
                player with no game that day; 3 puck lines / 3rd-period totals written two days after their game.
                The pick leaves W-L and units; the old grade is kept under outcome.graded_off_wrong_game.

Second pass (same day): 8 more picks, from the official NHL per-game figures and the team alias matcher
(python/team_aliases.py, which replaces the part-of-a-name team test):
  regrade (2): Garnet Hathaway hits over 2.5 on 11/14 (ESPN's revised 3 hits; the official NHL boxscore says 2:
                won -> lost); the Clippers team total under 119.5 on 11/02 written 'LA' (graded off Toronto's 125;
                the Clippers scored 118: lost -> won -- the tracker's own team-total pass makes the same flip once
                the alias table is merged, and this script then skips it).
  void    (3): NYI @ NYR puck line on 10/22 (no such game; graded off LA @ NYI), two MIA @ LA team totals dated
                11/03 (no such game that day; graded off MIA @ LAL).
  reverify (3): result unchanged, the record's game corrected (PHI @ OTT puck line on 11/19 graded off LA @ TOR;
                two Clippers 'LA' team totals graded off the opponent's score with the same result).

    python tools/restate_nhl_season_props.py                  # dry run: prints every change, writes nothing
    python tools/restate_nhl_season_props.py --apply          # writes data/all_picks_ledger.json
    python tools/restate_nhl_season_props.py --undo data/backup/restate_nhl_season.<stamp>.undo.json

--apply first saves a byte-for-byte copy of every file it changes (data/backup/all_picks_ledger.<stamp>.json; a
local safety copy, ~19 MB, not meant to be committed) and writes an undo manifest next to it. --undo restores
those bytes exactly, and refuses if the file changed since the apply (a tracker run in between) unless --force.

Runs only with PR #65's grader in all_picks_tracker (refuses otherwise: the old grader would re-settle a voided pick
off another night). Idempotent: a pick already restated, already corrected by the tracker's own pass, or changed
since the audit (result or recorded box row differ) is skipped and reported. Headline totals refresh on the next
all_picks_tracker run.
"""
from __future__ import annotations

import os
import sys
import json
import shutil
import hashlib
import argparse
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(ROOT, "python"))
import all_picks_tracker as T  # noqa: E402

TAG = "restate 2026-12-26: NHL pick graded off the wrong game (full season)"   # also tags the second pass's picks
EVIDENCE = os.path.join(HERE, "restate_nhl_season_evidence.json")
BACKUP_DIR = os.path.join(ROOT, "data", "backup")


def grader_fixed() -> bool:
    """PR #65's NHL grader (pick-date row only: _pick_day_row, with the ET-dating cut-over constant) and the team
    alias matcher (_same_team): a voided pick is retried by every tracker run, so with the old part-of-a-name
    matcher the NYI @ NYR puck line would re-settle off LA @ NYI."""
    return (hasattr(T, "_pick_day_row") and hasattr(T, "_NHL_ET_DATED_FROM") and not hasattr(T, "_nearest_row")
            and hasattr(T, "_same_team"))


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(path: str) -> str:
    a = os.path.abspath(path)
    return os.path.relpath(a, ROOT) if a.startswith(ROOT + os.sep) else a


def _abs(path: str) -> str:
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def _state(p, e):
    """'apply' or a reason to skip."""
    pd = str(p.get("date") or "")[:10]
    if any(r.get("reason") == TAG for r in (p.get("resettle_log") or [])):
        return "already restated"
    verify = str((p.get("outcome") or {}).get("verify") or "")
    if e["action"] == "void" and p.get("voided") and not p.get("settled"):
        return "already void"
    if (e["action"] == "reverify" and p.get("settled") and not p.get("voided") and p.get("result") == e["to"]
            and verify == e["outcome"]["verify"]):
        return "already correct (re-graded by the tracker)"
    if (e["action"] == "regrade" and p.get("settled") and not p.get("voided") and p.get("result") == e["to"]
            and verify.endswith(" on " + pd)):
        return "already correct (re-graded by the tracker)"
    if not p.get("settled") or p.get("voided") or p.get("result") != e["was"] or verify != (e.get("was_verify") or ""):
        return f"changed since the audit (result {p.get('result')}, verify ...{verify[-14:]})"
    return "apply"


def _restate(p, e, now):
    pd = str(p.get("date") or "")[:10]
    old_out = p.get("outcome") or {}
    if e["action"] == "void":
        where = f" ({e['final']}, ESPN {e['espn_id']})" if e.get("final") else ""
        note = f"no action: {e['note']}{where}; was graded off: {old_out.get('verify')}"
        p["settled"] = False
        p["result"] = "pending"
        p["payout_units"] = None
        p.pop("settled_at", None)
        p["voided"] = True
        p["voided_at"] = now
        p["voided_reason"] = note
        p["outcome"] = {"no_action": note, "graded_off_wrong_game": old_out}
        new = "void"
    elif e["action"] == "reverify":       # same result, the right game on the record; units unchanged
        new = e["to"]
        p["outcome"] = dict(e["outcome"], check=f"re-verified ({new} unchanged): was graded off {old_out.get('verify')}")
    else:
        dec = T._american_to_decimal(T._price_american(p))
        if dec is None:
            return None
        new = e["to"]
        p["outcome"] = dict(e["outcome"], check=f"re-graded from {e['was']}: was graded off {old_out.get('verify')}")
        p["result"] = new
        p["payout_units"] = round(dec - 1, 4) if new == "won" else -1.0
    p.setdefault("resettle_log", []).append({"at": now, "from": e["was"], "to": new, "reason": TAG,
                                              "cause": e["cause"]})
    return new


def undo(manifest_path: str, force: bool = False) -> int:
    with open(manifest_path) as f:
        man = json.load(f)
    for fe in man["files"]:
        path, bak = _abs(fe["path"]), _abs(fe["backup"])
        if _sha(bak) != fe["sha256_before"]:
            sys.exit(f"refusing --undo: backup {fe['backup']} does not match its recorded checksum")
        if os.path.exists(path) and _sha(path) != fe["sha256_after"] and not force:
            sys.exit(f"refusing --undo: {fe['path']} changed after the restatement (a later run wrote it); "
                     "--force restores the backup anyway and drops those later changes")
    for fe in man["files"]:
        path, bak = _abs(fe["path"]), _abs(fe["backup"])
        tmp = path + ".undo.tmp"
        shutil.copyfile(bak, tmp)
        os.replace(tmp, path)
        print(f"restored {fe['path']} from {fe['backup']} ({_sha(path)[:12]})")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="write the ledger (default: dry run)")
    ap.add_argument("--undo", metavar="MANIFEST", help="restore the files an --apply changed, byte for byte")
    ap.add_argument("--force", action="store_true", help="with --undo: restore even if the file changed since")
    ap.add_argument("--ledger", default=T.OUT, help=argparse.SUPPRESS)
    ap.add_argument("--evidence", default=EVIDENCE, help=argparse.SUPPRESS)
    ap.add_argument("--backup-dir", default=BACKUP_DIR, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.undo:
        return undo(args.undo, args.force)
    if not grader_fixed():
        sys.exit("refusing to run: all_picks_tracker lacks PR #65's NHL grader fix (_pick_day_row / "
                 "_NHL_ET_DATED_FROM) or the team alias matcher (_same_team); merge both first")
    with open(args.evidence) as f:
        manifest = json.load(f)["picks"]
    with open(args.ledger) as f:
        doc = json.load(f)
    by_id = {p.get("pick_id"): p for p in (doc.get("picks") or [])}
    now = dt.datetime.now().isoformat(timespec="seconds")
    tot = {}
    done, skipped = [], []
    for e in manifest:
        p = by_id.get(e["pick_id"])
        if p is None:
            skipped.append((e["pick_id"], "not in the working ledger"))
            continue
        st = _state(p, e)
        if st != "apply":
            skipped.append((e["pick_id"], st))
            continue
        b_units = float(p.get("payout_units") or 0)
        new = _restate(p, e, now)
        if new is None:
            skipped.append((e["pick_id"], "no price on record"))
            continue
        before, after = tot.setdefault(e.get("sport") or "NHL", ({"won": 0, "lost": 0, "units": 0.0},
                                                                  {"won": 0, "lost": 0, "void": 0, "units": 0.0}))
        before[e["was"]] += 1
        before["units"] += b_units
        after[new] += 1
        after["units"] += float(p.get("payout_units") or 0) if new != "void" else 0.0
        done.append(e["pick_id"])
        print(f"  {e['action']:8s} {e['was']:4s} -> {new:4s}  {e['pick_id']}  [{e['cause']}]")
    print(f"\n{len(done)} restated, {len(skipped)} skipped")
    for pid, why in skipped:
        print(f"  skipped {pid}: {why}")
    for sport, (before, after) in sorted(tot.items()):
        print(f"{sport} picks before: {before['won']}-{before['lost']}, {before['units']:+.3f}u")
        print(f"{sport} picks after:  {after['won']}-{after['lost']}, {after['void']} void, {after['units']:+.3f}u")
    if not args.apply:
        print("dry run: nothing written (add --apply to write the ledger)")
        return 0
    if not done:
        print("nothing to write")
        return 0
    stamp = dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    os.makedirs(args.backup_dir, exist_ok=True)
    base = os.path.splitext(os.path.basename(args.ledger))[0]
    bak = os.path.join(args.backup_dir, f"{base}.{stamp}.json")
    shutil.copyfile(args.ledger, bak)
    sha_before = _sha(args.ledger)
    if _sha(bak) != sha_before:
        sys.exit("backup copy does not match the ledger; nothing written")
    tmp = args.ledger + ".tmp"
    with open(tmp, "w") as f:
        json.dump(doc, f, indent=2)
    os.replace(tmp, args.ledger)
    man = {"tool": "tools/restate_nhl_season_props.py", "tag": TAG, "applied_at": now,
           "files": [{"path": _rel(args.ledger), "backup": _rel(bak),
                      "sha256_before": sha_before, "sha256_after": _sha(args.ledger)}],
           "restated": done}
    man_path = os.path.join(args.backup_dir, f"restate_nhl_season.{stamp}.undo.json")
    with open(man_path, "w") as f:
        json.dump(man, f, indent=2)
    print(f"wrote {_rel(args.ledger)} (backup {_rel(bak)}); undo: python tools/restate_nhl_season_props.py "
          f"--undo {_rel(man_path)}")
    print("headline totals refresh on the next all_picks_tracker run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
