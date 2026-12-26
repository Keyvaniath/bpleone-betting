"""2026-12-26 audit: tools/restate_nhl_season_props.py (full-season NHL restatement) on a synthetic ledger copy."""
import hashlib
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tools"))

import all_picks_tracker as T  # noqa: E402
import restate_nhl_season_props as R  # noqa: E402

with open(R.EVIDENCE) as _f:
    EVIDENCE = json.load(_f)["picks"]


def _sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def _pick(e, n):
    """A ledger row in the state the audit found it in."""
    return {"pick_id": e["pick_id"], "sport": e.get("sport", "NHL"), "date": e["pick_id"].rsplit("|", 1)[1],
            "player_or_matchup": e["pick_id"].split("|")[2].replace("_", " "), "market": e["pick_id"].split("|")[3],
            "settled": True, "result": e["was"], "payout_units": e["was_units"], "book_american": -120 - n % 40,
            "settled_at": "2026-12-01T00:00:00", "outcome": {"verify": e["was_verify"]}}


@pytest.fixture
def ledger(tmp_path):
    picks = [_pick(e, i) for i, e in enumerate(EVIDENCE)]
    picks.append({"pick_id": "other|NHL|x|HITS_OVER_1_5|2026-12-01", "sport": "NHL", "date": "2026-12-01",
                  "settled": True, "result": "won", "payout_units": 0.8, "outcome": {"verify": "x on 2026-12-01"}})
    path = tmp_path / "all_picks_ledger.json"
    with open(path, "w") as f:
        json.dump({"generated_at": "2026-12-26T00:00:00", "picks": picks}, f, indent=2)
    return str(path)


def _run(ledger, tmp_path, *extra):
    return R.main(["--ledger", ledger, "--backup-dir", str(tmp_path / "backup"), *extra])


def _load(path):
    with open(path) as f:
        return {p["pick_id"]: p for p in json.load(f)["picks"]}


def test_evidence_is_consistent():
    assert len(EVIDENCE) == len({e["pick_id"] for e in EVIDENCE}) == 147
    for e in EVIDENCE:
        pd = e["pick_id"].rsplit("|", 1)[1]
        assert e["action"] in ("regrade", "void", "reverify") and e["was"] in ("won", "lost")
        assert e["was_verify"] and e.get("sport", "NHL") in ("NHL", "NBA") and e["pick_id"].split("|")[1] == e.get("sport", "NHL")
        if e["action"] == "reverify":         # same result, another game on the record
            assert e["to"] == e["was"] and e["outcome"]["verify"] != e["was_verify"]
        elif e["action"] == "regrade":
            assert e["to"] in ("won", "lost") and e["to"] != e["was"]
            v = e["outcome"]["verify"]
            if "stat" in e["outcome"]:              # skater props: the pick-date row, never another game
                assert v.endswith(" on " + pd) and not e["was_verify"].endswith(" on " + pd)
        else:
            assert e["to"] == "void" and not e["was_verify"].endswith(" on " + pd)


def test_dry_run_writes_nothing(ledger, tmp_path):
    h = _sha(ledger)
    assert _run(ledger, tmp_path) == 0
    assert _sha(ledger) == h and not (tmp_path / "backup").exists()


def test_apply_is_idempotent_and_undo_restores_byte_for_byte(ledger, tmp_path, capsys):
    h0 = _sha(ledger)
    assert _run(ledger, tmp_path, "--apply") == 0
    out = capsys.readouterr().out
    assert "147 restated, 0 skipped" in out
    after = _load(ledger)
    n_void = sum(1 for e in EVIDENCE if e["action"] == "void")
    assert sum(1 for p in after.values() if p.get("voided") and not p.get("settled")) == n_void == 55
    for e in EVIDENCE:
        p = after[e["pick_id"]]
        assert p["resettle_log"][-1]["reason"] == R.TAG
        if e["action"] == "void":
            assert p["result"] == "pending" and p["payout_units"] is None and "settled_at" not in p
            assert p["outcome"]["graded_off_wrong_game"]["verify"] == e["was_verify"]
        elif e["action"] == "reverify":
            assert p["result"] == e["to"] and p["payout_units"] == e["was_units"] and p["settled"]
            assert p["outcome"]["verify"] == e["outcome"]["verify"] and e["was_verify"] in p["outcome"]["check"]
        else:
            assert p["result"] == e["to"]
            dec = T._american_to_decimal(p["book_american"])
            assert p["payout_units"] == (round(dec - 1, 4) if e["to"] == "won" else -1.0)
    assert after["other|NHL|x|HITS_OVER_1_5|2026-12-01"]["result"] == "won"      # untouched
    backups = sorted(os.listdir(tmp_path / "backup"))
    manifest = [b for b in backups if b.endswith(".undo.json")]
    copy = [b for b in backups if b.startswith("all_picks_ledger.")]
    assert len(manifest) == 1 and len(copy) == 1
    assert _sha(str(tmp_path / "backup" / copy[0])) == h0

    h1 = _sha(ledger)                       # second apply: nothing left to do, file untouched
    assert _run(ledger, tmp_path, "--apply") == 0
    out = capsys.readouterr().out
    assert "0 restated, 147 skipped" in out and "nothing to write" in out
    assert _sha(ledger) == h1

    assert R.main(["--undo", str(tmp_path / "backup" / manifest[0])]) == 0
    assert _sha(ledger) == h0


def test_undo_refuses_when_the_ledger_changed_since(ledger, tmp_path):
    _run(ledger, tmp_path, "--apply")
    man = [b for b in os.listdir(tmp_path / "backup") if b.endswith(".undo.json")][0]
    with open(ledger, "a") as f:
        f.write("\n")                       # a later tracker run wrote the file
    with pytest.raises(SystemExit):
        R.main(["--undo", str(tmp_path / "backup" / man)])
    assert R.main(["--undo", str(tmp_path / "backup" / man), "--force"]) == 0


def test_skips_picks_changed_since_the_audit(ledger, tmp_path, capsys):
    with open(ledger) as f:
        doc = json.load(f)
    reg = next(e for e in EVIDENCE if e["action"] == "regrade" and "stat" in e["outcome"])
    oth = next(e for e in EVIDENCE if e["action"] == "void")
    pd = reg["pick_id"].rsplit("|", 1)[1]
    for p in doc["picks"]:
        if p["pick_id"] == reg["pick_id"]:      # the tracker's own pass already corrected it
            p["result"] = reg["to"]
            p["outcome"] = dict(reg["outcome"])
        if p["pick_id"] == oth["pick_id"]:      # re-graded off another box since the audit
            p["outcome"] = {"verify": "someone else on " + pd}
    with open(ledger, "w") as f:
        json.dump(doc, f, indent=2)
    _run(ledger, tmp_path, "--apply")
    out = capsys.readouterr().out
    assert "145 restated, 2 skipped" in out
    assert "already correct (re-graded by the tracker)" in out and "changed since the audit" in out
    after = _load(ledger)
    assert after[reg["pick_id"]]["result"] == reg["to"] and "resettle_log" not in after[reg["pick_id"]]
    assert after[oth["pick_id"]]["settled"] is True


def test_refuses_without_the_grader_fix(ledger, tmp_path, monkeypatch):
    monkeypatch.setattr(T, "_nearest_row", lambda *a, **k: None, raising=False)    # the pre-PR #65 grader
    h = _sha(ledger)
    with pytest.raises(SystemExit):
        _run(ledger, tmp_path, "--apply")
    with pytest.raises(SystemExit):
        _run(ledger, tmp_path)
    assert _sha(ledger) == h


def test_second_pass_entries():
    """Hathaway hits 11/14 off the official NHL figure; the alias-matcher picks (NYI @ NYR void, Clippers 'LA')."""
    by = {e["pick_id"]: e for e in EVIDENCE}
    h = by["nhl_skater_hits_over_2_5|NHL|garnet_hathaway|HITS_OVER_2_5|2026-11-14"]
    assert (h["action"], h["was"], h["to"], h["outcome"]["actual"]) == ("regrade", "won", "lost", 2)
    n = by["nhl_pl_away_plus_1_5|NHL|New_York_Islanders___New_York_Rangers|AWAY_PLUS_1_5|2026-10-22"]
    assert n["action"] == "void" and "LA @ NYI" in n["note"]
    c = by["nba_tt_team_pts_under_119_5|NBA|LA___TOR___LA__|TEAM_PTS_UNDER_119_5|2026-11-02"]
    assert (c["sport"], c["was"], c["to"], c["outcome"]["team_total"]) == ("NBA", "lost", "won", 118)
    # the restatement's NBA regrade is exactly what the merged grader computes for that game
    p = {"sport": "NBA", "player_or_matchup": "LA  (TOR @ LA )", "market": "TEAM_PTS_UNDER_119.5", "date": "2026-11-02"}
    games = [{"date": "2026-11-02", "away_abbrev": "TOR", "home_abbrev": "LAC", "away_score": 125, "home_score": 118}]
    assert T._grade_wnba_team_total(p, games) == c["to"] and p["outcome"]["verify"] == c["outcome"]["verify"]


def test_tracker_flip_first_is_skipped(ledger, tmp_path, capsys):
    """The tracker's own team-total pass flips the Clippers pick once merged; the script then leaves it alone."""
    c = next(e for e in EVIDENCE if e["cause"] == "nba_la_read_as_away")
    with open(ledger) as f:
        doc = json.load(f)
    for p in doc["picks"]:
        if p["pick_id"] == c["pick_id"]:
            p["result"], p["payout_units"] = "won", 0.5
            p["outcome"] = dict(c["outcome"], check="re-graded from lost: team total read off the wrong team")
    with open(ledger, "w") as f:
        json.dump(doc, f, indent=2)
    _run(ledger, tmp_path, "--apply")
    out = capsys.readouterr().out
    assert "146 restated, 1 skipped" in out and "already correct (re-graded by the tracker)" in out
    assert _load(ledger)[c["pick_id"]]["payout_units"] == 0.5


def test_refuses_without_the_alias_matcher(ledger, tmp_path, monkeypatch):
    monkeypatch.delattr(T, "_same_team")
    with pytest.raises(SystemExit):
        _run(ledger, tmp_path)
