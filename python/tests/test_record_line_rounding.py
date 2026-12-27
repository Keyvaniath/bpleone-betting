"""The site's per-sport record line must not round its running total per pick
(that drifted NHL +0.10u / NBA -0.07u by Dec 26, 2026)."""
import re
from pathlib import Path

SRC = (Path(__file__).resolve().parents[1] / "all_picks_tracker.py").read_text()


def _by_sport_block() -> str:
    start = SRC.index("by_sport: Dict[str, Dict[str, Any]] = {}")
    end = SRC.index("# Last 7 days", start)
    return SRC[start:end]


def test_by_sport_sums_unrounded_then_rounds_once():
    block = _by_sport_block()
    assert not re.search(r'net_units"\]\s*=\s*round\(b\["net_units"\]\s*\+', block)
    assert 'b["net_units"] = round(b["net_units"], 3)' in block


def test_round_once_matches_exact_sum():
    pays = [0.909091] * 1403 + [-1.0] * 697
    per_pick = 0.0
    for x in pays:
        per_pick = round(per_pick + x, 3)
    exact = round(sum(pays), 3)
    assert abs(per_pick - exact) > 0.05      # the old way drifts
    total = 0.0
    for x in pays:
        total += x
    assert round(total, 3) == exact          # the new way doesn't
