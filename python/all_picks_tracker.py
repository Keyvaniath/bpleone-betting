"""
EdgeStat -- UNIFIED pick tracker for ALL surfaced picks.

Every pick the model surfaces (locks, whales, consensus, sharp, unders,
POD) goes into one append-only ledger. Each pick gets:
   permanent pick_id (deterministic: source|player|market|date)
   recorded probability + edge (raw + calibrated)
   source tag (which module surfaced it)
   settlement status + actual outcome
   payout in units (1u flat)

This is the TRAINING ground truth: every settled outcome feeds back
into per-source accuracy stats, calibration shrinkage, and module-
level reliability scores. Without this, the model can't learn.

Output: data/all_picks_ledger.json
   {
     totals, n_settled, n_pending,
     wins, losses, pushes, hit_rate, net_units, roi_pct,
     by_source: { source_name: {n, wins, losses, hit_rate, net_units} },
     by_market_family: { ... },
     by_sport: { ... },
     last_7_days: {...},
     picks: [ all picks with full details ]
   }
"""
from __future__ import annotations

import os
import json
import re
import unicodedata
import datetime as dt
from typing import Any, Dict, List, Optional, Tuple

try:
    from market_taxonomy import canonical_market as _canonical_market
except Exception:  # taxonomy is optional; fall back to the generic family
    _canonical_market = None
try:
    from market_taxonomy import sport_family as _sport_family
except Exception:
    def _sport_family(family, sport=None):
        return family
from team_aliases import same_team as _same_team


DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
OUT = os.path.join(DATA_DIR, "all_picks_ledger.json")
# RAISED 10000 -> 14000 (2026-09-03). The ledger had reached the old cap with
# ZERO eviction headroom: 9840 settled, 160 pending, 0 voided, 0 stale pendings.
# The eviction ladder below is correct -- it spends voided rows and dead
# pendings before touching history -- but with none of those left, every pick
# added was tail-cutting the OLDEST SETTLED RESULT. The public track record was
# silently shrinking by exactly as many rows as the desks produced each day,
# which is the same erosion caught on 2026-07-06 (settled fell 6526 -> 6357),
# returning by a different route now that the signal-free rows are exhausted.
# Discovered while adding the CFB desk: a new pick source against a zero-
# headroom ledger buys its rows with real settled history. Raising the cap does
# not restate anything -- past evictions are already gone from the artifact
# (recoverable from git) -- it stops the bleeding going forward.
# RAISED 14000 -> 20000 (2026-10-22). The cap bound again the day the
# pipeline recovered: 14,000 rows with 957 voided left to spend while NFL
# (589 props for Week 8), NBA (opening week) and NHL restarted at once --
# ~5 days before eviction began archiving SETTLED history and the public
# record silently became a rolling window. Eviction is lossless now
# (data/ledger_archive.json), but whether the headline is all-time or a
# window is a published-numbers decision, so this keeps it all-time until
# that call is made. ~11.5MB at 14k -> ~16.5MB at 20k; client pages read the
# recent_picks.json digest, never this file.
MAX_PICKS = 20000


def _load(p):
    if not os.path.exists(p): return {}
    try:
        with open(p) as f: return json.load(f)
    except Exception: return {}


def _today_date_str() -> str:
    return dt.date.today().isoformat()


def _safe_id(s):
    return re.sub(r"[^a-zA-Z0-9_]", "_", str(s or "?"))[:40]


def _norm_name(s) -> str:
    """Accent/case-insensitive player-name key. Feeds and generators disagree on
    accents (pick 'teoscar hernandez' vs gamelog 'Teoscar Hernandez' with a
    combining accent) -- every by_name build and lookup must go through this or
    the pick silently never matches and voids."""
    s = unicodedata.normalize("NFD", str(s or ""))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().strip()
    # Generational suffixes (2026-10-28): NFL generators write 'travis etienne'
    # / 'michael pittman', the ESPN box writes 'Travis Etienne Jr.' -- those
    # props never matched and aged into 'unsettleable' voids. Drop the suffix
    # (and its periods) on both sides.
    s = re.sub(r"[\s,]+(jr|sr|ii|iii|iv|v)\.?$", "", s.replace("’", "'"))
    return s.strip()


def _pick_id(source, sport, player_or_matchup, market, date_str):
    return f"{_safe_id(source)}|{_safe_id(sport)}|{_safe_id(player_or_matchup)}|{_safe_id(market)}|{date_str}"


def _market_family(market, sport=None):
    """Line-stripped family; NHL / NBA / WNBA families carry the sport (market_taxonomy.sport_family)."""
    if not market: return _sport_family("unknown", sport)
    m = re.sub(r"_(?:over|under)?_?-?\d+(?:\.\d+)?$", "", str(market))
    m = re.sub(r"_(over|under)$", r"_\1", m)
    return _sport_family(m.lower() or "unknown", sport)


def _canon_family(market, sport=None):
    """Canonical (deduplicated) family for a recognized MLB prop, else the generic
    line-stripped family -- so the SAME bet under different names pools into one
    key (1_plus_hr / to_hit_hr_yes / pp_batter_home_runs -> mlb_hr_0.5_over),
    instead of fragmenting the learning signal across 3-4 families.
    (2026-12-26 audit) Pass the pick's sport: an NHL hits prop parsed as mlb_hit_1.5_over and pooled into the
    MLB family; with the sport it is nhl_hits_1.5_over (see market_taxonomy.sport_family)."""
    if _canonical_market is not None:
        try:
            c = _canonical_market(market)
            if c:
                return _sport_family(c, sport)
        except Exception:
            pass
    return _market_family(market, sport)


def _american_to_decimal(a):
    if a is None or not isinstance(a, (int, float)): return None
    if a >= 0: return 1 + a / 100
    return 1 + 100 / abs(a)


def _calibrated_prob(raw, market, sport=None):
    """Isotonic recalibration of a RAW model prob -> honest prob for `market`,
    keyed by the canonical market family (identity if the family has too little
    settled history).

    ADDITIVE BY CONTRACT: this never replaces p_predicted. The recalibration
    engine learns its transform from p_predicted -> outcome, so feeding it back
    its own calibrated output would make the model train on itself and collapse
    the transform toward the identity. p_calibrated is a derived view for honest
    display + a calibrated-reliability readout only; p_predicted stays raw so the
    learning loop keeps an untouched signal to calibrate against."""
    try:
        rv = float(raw)
    except (TypeError, ValueError):
        return None
    if not (0.0 < rv < 1.0):
        return None
    try:
        import recalibration as _rc
        return round(float(_rc.recalibrate(rv, market, sport)), 4)
    except Exception:
        return None


# MLB book bleeds juice on heavy favorites (model overconfidence): skip MLB picks
# priced at/below this fair-odds floor. -150 = the threshold Brandon flagged and the
# data confirms (everything <=-150 is -EV on realized hit rate). Other sports +
# the MLB-PP player-prop book (which cashes its favorites) are untouched.
MLB_FAV_PRICE_FLOOR = -150


def _price_corrections(history):
    """Disclosure block for the placeholder-price corrections (counts live from
    the ledger + archive; the before/after headline figures are the measured
    restatements, fixed history). track-record.html renders it."""
    rows = list(history) + list(_load(ARCHIVE_PATH).get("picks") or [])
    seen, rp, vm, vt = set(), {"2026-10-23": 0, "2026-10-26": 0}, 0, 0
    rt, vu = 0, 0
    for p in rows:
        pid = p.get("pick_id")
        if pid in seen:
            continue
        seen.add(pid)
        why = str((p.get("repriced") or {}).get("reason") or "")
        if why.startswith("2026-10-26: total graded"):
            rt += 1
        elif why[:10] in rp:
            rp[why[:10]] += 1
        vr = str(p.get("voided_reason") or "")
        vm += vr.startswith("unpriced moneyline")
        vt += vr.startswith("unpriced total")
        vu += vr.startswith("unposted total")
    mf_rp = sum(1 for p in rows if str((p.get("repriced") or {}).get("reason") or "").startswith("2026-11-03: curated, graded at the model"))
    mf_vd = sum(1 for p in rows if str(p.get("voided_reason") or "").startswith("unpriced: curated, graded at the model"))
    ph_rp = sum(1 for p in rows if str((p.get("repriced") or {}).get("reason") or "").startswith("2026-11-03: graded at a placeholder"))
    ph_vd = sum(1 for p in rows if str(p.get("voided_reason") or "").startswith("unpriced: graded at a placeholder"))
    nba_regraded = sum(1 for p in rows if str(p.get("sport") or "").upper() == "NBA"
                       and any("wrong game" in str(x.get("reason") or "") for x in (p.get("resettle_log") or [])))
    n_norm = sum(1 for p in rows if p.get("stake_normalized"))
    return [
        {"date": "2026-11-03", "label": "price provenance", "n_repriced": 0, "n_voided": 1,
         "counts_text": "every pick now carries price_provenance (A timestamped book / B reconstructed or "
                        "untimestamped book / C no sportsbook price); 1 curated total found with no book price, voided",
         "curated_before": "290-243 (-0.74%, -3.92u)", "curated_after": "289-243 (-0.86%, -4.60u)",
         "note": ("Each pick is classed by where its graded price came from. The curated record is now "
                  "entirely class B (sportsbook prices reconstructed from pre-game snapshots, or stamped "
                  "without a timestamp); class A -- a timestamped quote at pick time -- starts with picks "
                  "logged from 2026-11-03. One curated MLB total (9/22 MIL @ PHI over 7.5, written in "
                  "lower case) had been missed by the earlier pass and was graded at the model's price; no "
                  "book posted that line, so it is voided.")},
        {"date": "2026-11-03", "label": "PrizePicks split out + flat 1u stakes", "n_repriced": 0, "n_voided": 0,
         "counts_text": (f"587 PrizePicks props moved to their own line; {n_norm} locks-history picks rescaled "
                         "from a ~0.06u stake to the flat 1u"),
         "curated_before": "785-335 (+13.54%, +151.66u)", "curated_after": "290-243 (-0.74%, -3.92u)",
         "note": ("The curated headline is now graded at real sportsbook prices only. 587 curated "
                  "PrizePicks props (May 19 - July 9) had been graded at PrizePicks' per-leg break-even "
                  "(-136, a 2-pick Power Play) -- not a sportsbook line, and a single leg cannot be bet "
                  "alone -- and they were almost all of the curated profit. They keep their own labelled "
                  "line (495-92, +271.97u at a flat 1u: 249 of them had been imported from the old locks "
                  "history at a ~0.06u stake and were rescaled). Its 84% hit rate is far above anything "
                  "else on the site and comes from that import; treat it as unverified.")},
        {"date": "2026-11-03", "label": "curated game lines at the model's price", "n_repriced": mf_rp,
         "n_voided": mf_vd,
         "curated_before": "803-345 (+13.73%, +157.67u)", "curated_after": "785-335 (+13.54%, +151.66u)",
         "note": ("Curated MLB moneylines and totals that had no book price stamped were graded at the "
                  "model's own fair price (8/4 TOR @ HOU home at -106 when the book had -144; LAD @ CHC LAD at "
                  "+107 vs -131). Each was re-priced "
                  "at the real pre-game book price (same sources and rules as the placeholder pass), or "
                  "voided when none is on record.")},
        {"date": "2026-11-03", "label": "placeholder prices", "n_repriced": ph_rp, "n_voided": ph_vd,
         "curated_before": "912-420 (+13.87%, +184.81u)", "curated_after": "803-345 (+13.73%, +157.67u)",
         "note": ("Every settled pick still graded at a -110 that no book posted -- the grader's fallback "
                  "when a pick had no price, or a board that filled in -110 when its line was missing -- was "
                  "checked against the prices books actually posted before first pitch (git history: "
                  "DraftKings, then the Odds API, then Bovada; the exact line for totals, never a snapshot "
                  "after first pitch). Found: graded at that real price. Not found -- every player prop "
                  "(1+ hit, home run: no sportsbook prop prices were ever recorded) and the totals no book "
                  "showed -- voided, wins and losses alike. The 1+ hit props had been overpaid at -110 (real "
                  "prices run near -250): curated drops ~27u. The home-run props had been underpaid (real "
                  "prices run +300 and longer) and were not curated: the all-picks line moves from -3,732u "
                  "to -3,644u.")},
        {"date": "2026-11-03", "label": "NBA grading", "n_repriced": 0, "n_voided": 0,
         "counts_text": (f"520 settled (190 had been voided as unsettleable, 330 sat pending), "
                         f"{nba_regraded} re-graded against the right game"),
         "record_label": "NBA picks (not part of the curated record)",
         "curated_before": "270-160 (-25.20u), 570 void", "curated_after": "596-337 (-40.01u), 380 void",
         "note": ("NBA picks were dated by the UTC date of tip-off, so every 10 PM ET game carried the "
                  "next day's date: no box score matched and the pick voided as unsettleable, or, on a "
                  "back-to-back, it was graded against the next night's game. Team-points, free-throw "
                  "and full-name team totals had no working grader. Picks are now dated to the US/Eastern "
                  "game day and graded by matchup; settled picks inside the box-score window were re-checked. "
                  "Units are at the model's own fair odds (a calibration measure).")},
        {"date": "2026-10-23", "n_repriced": rp["2026-10-23"], "n_voided": vm,
         "curated_before": "943-436 (+17.21%)", "curated_after": "936-434 (+16.02%, +219.45u)",
         "note": ("MLB moneylines recorded when no book price was loaded had been graded at a "
                  "placeholder -110. Each was re-priced at the real DraftKings pre-game line "
                  "(from the snapshot history), or voided when no real line exists.")},
        {"date": "2026-10-26", "n_repriced": rp["2026-10-26"], "n_voided": vt,
         "curated_before": "936-434 (+16.02%, +219.45u)", "curated_after": "932-429 (+14.38%, +195.69u)",
         "note": ("The same gap on the away side (+100) and the total (8.5), plus Play-of-the-Day "
                  "moneylines recorded at in-play Bovada prices (10/13 TBR at +940 when DraftKings' "
                  "pre-game line was -137). Every MLB moneyline is now graded at the DraftKings "
                  "pre-game line; Play-of-the-Day totals whose 8.5 line DraftKings never posted were "
                  "voided -- a bet on a line that did not exist has no honest result.")},
        {"date": "2026-10-26", "label": "totals", "n_repriced": rt, "n_voided": vu,
         "curated_before": "932-429 (+14.38%, +195.69u)", "curated_after": "902-412 (+14.03%, +184.34u)",
         "note": ("Top 25 and the Under Alerts read the same placeholder 8.5 total, and some "
                  "totals were taken from in-play boards. Every settled MLB total was checked "
                  "against the lines books posted before first pitch: picks on a line no book "
                  "posted pre-game were voided (they had gone 30-17 -- e.g. UNDER 8.5 when the "
                  "real total was 6.5), and picks on DraftKings' line are now graded at its real "
                  "over/under juice instead of a flat -110.")},
    ]


def _price_american(p: Dict[str, Any]):
    """The price a pick is GRADED at: the real book line when known
    (book_american, stamped at intake or by the 2026-10-23 re-price), else the
    recorded fair_american. fair_american stays as recorded because the Alpha
    locks key on it."""
    b = p.get("book_american")
    return b if b is not None else p.get("fair_american")


def _is_mlb_moneyline_market(p: Dict[str, Any]) -> Optional[str]:
    """'home' / 'away' when p is an MLB moneyline, else None."""
    if str(p.get("sport") or "").upper() != "MLB":
        return None
    m = str(p.get("market") or "").lower()
    if "ml_home" in m or m in ("home ml", "home_ml"):
        return "home"
    if "ml_away" in m or m in ("away ml", "away_ml"):
        return "away"
    t = re.fullmatch(r"([a-z]{2,4})_ml", m)
    mu = str(p.get("player_or_matchup") or p.get("matchup") or "")
    if t and "@" in mu:
        aw, hm = [x.strip().lower() for x in mu.split("@", 1)]
        team = t.group(1)
        same = lambda a, b: bool(a and b) and (a == b or a.startswith(b) or b.startswith(a))
        if same(team, hm) and not same(team, aw):
            return "home"
        if same(team, aw) and not same(team, hm):
            return "away"
    return None


def _is_mlb_juice_favorite(p: Dict[str, Any]) -> bool:
    if (p.get("sport") or "").upper() != "MLB":
        return False
    try:
        fa = float(_price_american(p))
    except (TypeError, ValueError):
        return False
    return fa <= MLB_FAV_PRICE_FLOOR


INACTIVE_BLOCKED: List[str] = []


def _block_inactive_players(picks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Intake gate (2026-10-28): an NFL/NHL PLAYER prop is logged only if the
    player is actually playing -- present in that sport's box logs recently.

    Generators build from rosters/baselines with no injury or depth check: Week 8
    NFL had 228 props on players with no box line (injured, benched, backup QBs)
    and NHL logged blocks props on retired defensemen. Each aged into a void --
    a record full of bets nobody could have made. Team / game subjects ('@' or a
    known team name) are exempt, and the gate stands down for a sport whose box
    feed looks unhealthy (fewer than 150 players) rather than blocking a slate.
    NHL: anywhere in the feed's rolling window. NFL: a row within 16 days (bye).
    NBA (2026-11-03): a row within 5 days -- teams play every ~2 days, and
    props on players out for weeks (Edwards since 10/26, Fox with no game at
    all) were most of the NBA picks that could never settle."""
    INACTIVE_BLOCKED.clear()
    today = dt.date.today()
    feeds = {}
    for sp, f, days in (("NFL", "nfl_player_gamelogs.json", 16), ("NHL", "nhl_player_gamelogs.json", 21),
                        ("NBA", "nba_player_gamelogs.json", 5)):
        by = _load(os.path.join(DATA_DIR, f)).get("by_name") or {}
        if len(by) < 150:
            continue
        cut = (today - dt.timedelta(days=days)).isoformat()
        names = set()
        for k, v in by.items():
            if any(str(g.get("date") or "")[:10] >= cut for g in ((v or {}).get("games") or [])):
                names.add(_nfl_key(k))
        hist = _load(os.path.join(DATA_DIR, f"{sp.lower()}_historical.json")).get("games") or []
        teams = set()
        for g in hist:
            for k in ("home_name", "away_name", "home_abbrev", "away_abbrev"):
                if g.get(k):
                    teams.add(_nfl_key(g[k]))
        if names:
            feeds[sp] = (names, teams)
    out = []
    for p in picks:
        sp = str(p.get("sport") or "").upper()
        subj = str(p.get("player_or_matchup") or "")
        if sp in feeds and subj and "@" not in subj:
            names, teams = feeds[sp]
            key = _nfl_key(subj)
            if key not in teams and key not in names:
                INACTIVE_BLOCKED.append(f"{sp} {subj}")
                continue
        out.append(p)
    return out


def _nfl_key(nm) -> str:
    """Name key tolerant of punctuation and generational suffixes (shared by the
    NFL/NHL activity gate): 'Ja'Marr Chase' / 'jamarr chase', 'X Jr.' / 'x'."""
    nm = re.sub(r"[.'’-]", "", _norm_name(nm))
    return re.sub(r"\s+(jr|sr|ii|iii|iv|v)$", "", re.sub(r"\s+", " ", nm)).strip()


SOURCE_MAX_AGE_H = 48
STALE_SOURCES_SKIPPED: List[str] = []


def _collect_picks_from_sources() -> List[Dict[str, Any]]:
    """Pull picks from every surfacing module today and normalize."""
    date_str = _today_date_str()
    out = []
    # STALENESS GUARD (2026-10-28): intake trusted any source file whatever its
    # age. During the 9/22-10/22 outage nhl_period_totals_props.json was never
    # regenerated, and its month-old games (VAN @ CGY, UTA @ LAK, VGK @ SJS) were
    # re-logged as new picks under each new date -- games that never happened.
    # A source whose generated_at is older than SOURCE_MAX_AGE_H contributes
    # nothing; the skipped files are printed and published.
    STALE_SOURCES_SKIPPED.clear()

    _real_load = globals()["_load"]

    def _load(p):
        o = _real_load(p)
        g = o.get("generated_at") if isinstance(o, dict) else None
        try:
            age_h = (dt.datetime.now() - dt.datetime.fromisoformat(str(g)[:19])).total_seconds() / 3600
        except Exception:
            return o
        if age_h > SOURCE_MAX_AGE_H:
            STALE_SOURCES_SKIPPED.append(f"{os.path.basename(p)} ({age_h:.0f}h old)")
            return {}
        return o

    # Today's Top Plays (top_25) -- the master board
    top = _load(os.path.join(DATA_DIR, "todays_top_plays.json"))
    for p in (top.get("top_25") or []):
        out.append({
            "source": "top_25_board",
            "sport": p.get("sport"),
            "player_or_matchup": p.get("player_or_matchup"),
            "market": p.get("market"),
            "prob": p.get("prob"),
            "raw_prob": p.get("raw_prob"),
            "edge_pct": p.get("edge_pct"),
            "fair_american": p.get("fair_american"),
            # the genuine quote the board ranked it on (2026-11-03): graded at
            # book_american, provenance from the quote -- never the model's price
            "book_american": p.get("book_american"),
            "quote": p.get("quote"),
            "primary_source_module": p.get("source"),
        })

    # Whales
    whales = _load(os.path.join(DATA_DIR, "whale_picks.json"))
    for w in (whales.get("whales") or []):
        if w.get("tier") in ("WHALE", "STRONG"):
            out.append({
                "source": f"whale_{w.get('tier','?').lower()}",
                "sport": w.get("sport"),
                "player_or_matchup": w.get("player_or_matchup"),
                "market": w.get("market"),
                "prob": w.get("prob"),
                "edge_pct": w.get("edge_pct"),
                "fair_american": w.get("fair_american"),
                "tier": w.get("tier"),
                "confluence_score": w.get("confluence_score"),
            })

    # Consensus picks (multi-module agreement)
    consensus = _load(os.path.join(DATA_DIR, "consensus_picks.json"))
    for c in (consensus.get("top_15_hit_boost_consensus") or []):
        if c.get("tier") in ("ELITE", "STRONG"):
            out.append({
                "source": f"consensus_hit_{c.get('tier','?').lower()}",
                "sport": "MLB",
                "player_or_matchup": c.get("batter"),
                "market": "1_plus_hit",
                "prob": None,   # consensus doesn't have unified prob -- it's the agreement that matters
                "tier": c.get("tier"),
                "n_agreeing": c.get("n_agreeing"),
            })
    for c in (consensus.get("top_15_hr_boost_consensus") or []):
        if c.get("tier") in ("ELITE", "STRONG"):
            out.append({
                "source": f"consensus_hr_{c.get('tier','?').lower()}",
                "sport": "MLB",
                "player_or_matchup": c.get("batter"),
                "market": "1_plus_hr",
                "prob": None,
                "tier": c.get("tier"),
                "n_agreeing": c.get("n_agreeing"),
            })

    # NFL / NHL game lines (2026-10-28): moneylines at the DraftKings price,
    # only when the desk's walk-forward-fitted blend clears its EV bar. Logged as
    # their own sources (never curated by prefix) -- a forward test of the
    # backtest, graded at book_american = the DK price at pick time.
    gld = _load(os.path.join(DATA_DIR, "game_lines_desk.json"))
    for _sp, _d in ((gld.get("sports") or {}).items()):
        for r in (_d.get("board") or []):
            pk = r.get("pick")
            if not pk or not r.get("game_date"):
                continue
            # (2026-12-15) an NBA / NHL desk pick is logged only once the day's news is out (play_of_day.news_pending);
            # until then the board shows it as HOLD. The NFL desk is not gated: it bets when its edge appears.
            if _news_pending(_sp, r.get("game_date"), r.get("commence") or (r.get("quote") or {}).get("scheduled_start")):
                continue
            out.append({
                "source": f"{_sp}_game_ml",
                "sport": _sp.upper(),
                "player_or_matchup": r.get("matchup"),
                "market": pk.get("market"),
                "prob": pk.get("prob"),
                "edge_pct": round((pk.get("ev") or 0) * 100, 2),
                "fair_american": pk.get("fair_american"),
                "book_american": pk.get("book_american"),
                "game_date": r.get("game_date"),
                "event_id": r.get("event_id"),
                "desk_verdict": ("proven" if _d.get("proven") else "unproven"),
                "desk_model": _d.get("model_version"),
                "quote": r.get("quote"),
            })

    # Strong unders
    unders = _load(os.path.join(DATA_DIR, "mlb_unders_alerts.json"))
    for u in (unders.get("strong_unders") or []):
        market_total = u.get("market_total")
        out.append({
            "source": "mlb_under_alert",
            "sport": "MLB",
            "player_or_matchup": u.get("matchup"),
            "market": f"UNDER_{market_total}" if market_total else "UNDER",
            "prob": None,   # signal score, not prob
            "tier": u.get("tier"),
            "under_signal_score": u.get("under_signal_score"),
        })

    # Sharp action (positive signals only -- model + market agree)
    sharp = _load(os.path.join(DATA_DIR, "sharp_action_radar.json"))
    for s in (sharp.get("positive_signals") or []):
        if s.get("intensity") in ("STRONG", "ELITE"):
            out.append({
                "source": f"sharp_{s.get('intensity','?').lower()}",
                "sport": "MLB",
                "player_or_matchup": s.get("matchup"),
                "market": s.get("market"),
                "prob": s.get("model_prob"),
                "edge_pct": s.get("model_edge_pct"),
                "tier": s.get("intensity"),
                "shift_pp": s.get("shift_pp"),
            })

    # 5 daily locks
    locks_today = _load(os.path.join(DATA_DIR, "locks_history.json"))
    for L in (locks_today.get("todays_locks") or []):
        out.append({
            "source": "lock_of_day",
            "sport": L.get("sport"),
            "player_or_matchup": L.get("player_or_matchup"),
            "market": L.get("market"),
            "prob": L.get("prob"),
            "edge_pct": L.get("edge_pct"),
            "fair_american": L.get("fair_american"),
        })

    # POD
    pod = _load(os.path.join(DATA_DIR, "pod_pl.json"))
    if pod.get("todays_pod"):
        t = pod["todays_pod"]
        out.append({
            "source": "pod",
            "sport": "MLB",
            "player_or_matchup": t.get("matchup"),
            "market": t.get("label"),
            "prob": t.get("model_prob"),
            "edge_pct": t.get("raw_edge_pct"),
            "fair_american": t.get("market_price"),
        })

    # Cross-sport Play of the Day (2026-11-05): the desk pick featured today.
    # Listed AFTER the desk rows above, so the add-guard folds this copy onto the
    # desk's own row as also_sources=pod (pod_pl_tracker mirrors it from there).
    pod2 = _load(os.path.join(DATA_DIR, "play_of_day.json"))
    pl = pod2.get("play")
    # (2026-11-11) tiers 1-3 only: a featured LEAN (tier 4) is not a Play of the
    # Day pick for the record -- "pod" is a curated source and a lean is not an
    # edge. Leans are logged below under their own source.
    if pl and 1 <= (pl.get("tier") or 0) <= 3 and pl.get("game_date") and pl.get("book_american") is not None:
        out.append({
            "source": "pod",
            "sport": pl.get("sport"),
            "player_or_matchup": pl.get("matchup"),
            "market": pl.get("market"),
            "prob": pl.get("model_prob"),
            "edge_pct": pl.get("ev_pct"),
            "fair_american": pl.get("fair_american"),
            "book_american": pl.get("book_american"),
            "game_date": pl.get("game_date"),
            "event_id": pl.get("event_id"),
            "desk_verdict": pl.get("desk_verdict"),
            "pod_tier": pl.get("tier"),
            "quote": pl.get("quote"),
        })

    # Per-sport model leans (2026-11-11, Brandon: "a play of the day for each of
    # the 4 sports when they play"). On a day a desk has no EV pick, its play is
    # a lean: the favourite the model and DraftKings agree on. NOT an edge and
    # NOT curated ("sport_lean" matches no curated prefix); logged at the real DK
    # price so the page can show an honest forward record next to the backtest.
    # (2026-11-11, later) a sport play that IS a desk pick (tiers 1-3) is tagged
    # "sport_play": listed after the desk rows, so the add-guard folds it onto the
    # desk's own row as also_sources=sport_play -- attribution only, one row, and
    # "sport_play" matches no curated prefix. That is what lets the page show each
    # day's play per sport with its result, whatever its tier.
    for sp_play in (pod2.get("sport_plays") or []):
        if sp_play.get("tier") not in (1, 2, 3) or not sp_play.get("game_date") or sp_play.get("book_american") is None:
            continue
        out.append({
            "source": "sport_play",
            "sport": sp_play.get("sport"),
            "player_or_matchup": sp_play.get("matchup"),
            "market": sp_play.get("market"),
            "prob": sp_play.get("model_prob"),
            "edge_pct": sp_play.get("ev_pct"),
            "fair_american": sp_play.get("fair_american"),
            "book_american": sp_play.get("book_american"),
            "game_date": sp_play.get("game_date"),
            "event_id": sp_play.get("event_id"),
            "desk_verdict": sp_play.get("desk_verdict"),
            "pod_tier": sp_play.get("tier"),
            "quote": sp_play.get("quote"),
        })
    # (2026-12-15, Brandon: "leans info only") a lean is shown on the site but is no longer
    # logged as a bet: 125 of 126 leans had edge under 3% (they are priced at DraftKings'
    # no-vig line, so their edge is about zero or negative by design). LEANS_ARE_BETS=False
    # keeps new lean rows out of the ledger; rows logged before stay, and _board_block keeps
    # them out of every bet record.
    for sp_play in ((pod2.get("sport_plays") or []) if LEANS_ARE_BETS else []):
        if sp_play.get("tier") != 4 or not sp_play.get("game_date") or sp_play.get("book_american") is None:
            continue
        out.append({
            "source": "sport_lean",
            "sport": sp_play.get("sport"),
            "player_or_matchup": sp_play.get("matchup"),
            "market": sp_play.get("market"),
            "prob": sp_play.get("model_prob"),
            "edge_pct": sp_play.get("ev_pct"),
            "fair_american": sp_play.get("fair_american"),
            "book_american": sp_play.get("book_american"),
            "game_date": sp_play.get("game_date"),
            "event_id": sp_play.get("event_id"),
            "desk_verdict": "lean",
            "pod_tier": 4,
            "quote": sp_play.get("quote"),
        })

    # The Board (2026-11-12): every graded bet (A/B/C) on board.json, then the
    # day's locked Alpha picks. Listed AFTER the desk rows and the leans above,
    # so a bet that is already a desk pick or the sport's lean folds onto that
    # row (also_sources) and only the remaining leans become rows of their own.
    # "board_pick" / "board_alpha" match no curated prefix, and neither counts
    # as calibration evidence (prob_calibration.judged).
    board = _load(os.path.join(DATA_DIR, "board.json"))
    # (2026-11-12, found on the first live run) the Alpha tag must carry the LOCKED entry --
    # its locked price, grade and score -- not the current board row: WSH @ NJ was locked
    # at -155 and the current line was -162 when the ledger first saw it.
    _alpha = board.get("alpha") or {}
    _alpha_rows = list(_alpha.get("picks") or []) if _alpha.get("status") == "locked" else []
    for tag, rows_b in (("board_pick", board.get("picks") or []),
                        ("board_alpha", _alpha_rows)):
        for bp in rows_b:
            if bp.get("grade") not in _bet_grades() or not bp.get("game_date") or bp.get("book_american") is None:
                continue
            # WHEN a board bet is taken (2026-11-13, "think like a sharp"): a desk pick (A/B) is
            # an edge at the posted price, and a sharp bets when the edge appears -- the NFL desk
            # took DET +110 on Tuesday that closed -155. So desk picks are logged the first time
            # the board shows them, any day, at that price. A lean (C) is not an edge and depends
            # on the day's injury news, so it is logged on its game day only.
            if bp.get("game_date") != board.get("date_et") and not (tag == "board_pick" and bp.get("grade") in ("A", "B")):
                continue
            out.append({
                "source": tag,
                "sport": bp.get("sport"),
                "player_or_matchup": bp.get("matchup"),
                "market": bp.get("market"),
                "prob": bp.get("model_prob"),
                "edge_pct": bp.get("ev_pct"),
                "fair_american": bp.get("fair_american"),
                "book_american": bp.get("book_american"),
                "game_date": bp.get("game_date"),
                "event_id": bp.get("event_id"),
                "desk_verdict": "lean" if bp.get("kind") == "lean" else bp.get("grade"),
                "pod_tier": bp.get("tier"),
                "board_grade": bp.get("grade"),
                "board_score": bp.get("score"),
                # the price THE BOARD showed (review 2026-11-12): when this tag folds onto a row
                # logged earlier at another price, the board's record still uses its own price
                ("alpha_price" if tag == "board_alpha" else "board_price"): bp.get("book_american"),
                # (2026-11-13 review) the LOCKED Alpha entry's grade and score: a desk pick taken on
                # Tuesday as a B can be locked as Sunday's Alpha as a C lean; the Alpha record must
                # say what the Alpha list published
                **({"alpha_grade": bp.get("grade"), "alpha_score": bp.get("score")} if tag == "board_alpha" else {}),
                "quote": bp.get("quote"),
            })

    # MLB pitcher Quality Start strong edges
    qs = _load(os.path.join(DATA_DIR, "mlb_pitcher_quality_start_props.json"))
    for r in (qs.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_qs_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("pitcher"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB to-score-a-run yes/no strong edges
    run_yn = _load(os.path.join(DATA_DIR, "mlb_to_score_run_yn.json"))
    for r in (run_yn.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_run_{bm.get('market', '').lower()}",
                "projection": r.get("expected_runs"),
                "sport": "MLB",
                "player_or_matchup": r.get("batter"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB to-record-a-hit yes/no strong edges
    hit_yn = _load(os.path.join(DATA_DIR, "mlb_to_record_hit_yn.json"))
    for r in (hit_yn.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_hit_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("batter"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB first inning HR strong edges
    fhr = _load(os.path.join(DATA_DIR, "mlb_first_inning_hr_yn.json"))
    for r in (fhr.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_first_inning_hr_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB Innings 7-9 totals strong edges
    inn79 = _load(os.path.join(DATA_DIR, "mlb_innings_7_9_totals.json"))
    for r in (inn79.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_inn_7_9_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB Innings 4-6 totals strong edges
    inn46 = _load(os.path.join(DATA_DIR, "mlb_innings_4_6_totals.json"))
    for r in (inn46.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_inn_4_6_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB Innings 1-3 totals strong edges
    inn13 = _load(os.path.join(DATA_DIR, "mlb_innings_1_3_totals.json"))
    for r in (inn13.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_inn_1_3_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # F5 (First 5 innings) strong edges
    f5 = _load(os.path.join(DATA_DIR, "mlb_first5_market.json"))
    for r in (f5.get("strong_edges") or []):
        be = r.get("best_edge") or {}
        if be.get("model_p"):
            out.append({
                "source": "mlb_f5",
                "sport": "MLB",
                "player_or_matchup": r.get("matchup"),
                "market": (be.get("market") or "").lower(),
                "prob": be.get("model_p"),
                "fair_american": be.get("fair_odds"),
                "p_predicted": be.get("model_p"),  # for Brier
            })

    # UFC strikes/TDs strong edges
    ufc_st = _load(os.path.join(DATA_DIR, "ufc_strikes_takedowns_props.json"))
    for r in (ufc_st.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"ufc_{bm.get('market', '').lower()}",
                "sport": "UFC",
                "player_or_matchup": r.get("fighter"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # UFC first-round-finish (gradeable: settle vs the fight's ending round). The
    # strikes/TD props above need a fighter-stats feed we don't have; this one
    # needs only the round the fight ended, which the result feed provides.
    ufc_r1 = _load(os.path.join(DATA_DIR, "ufc_first_round_finish.json"))
    for r in (ufc_r1.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        fa, fb = r.get("fighter_a"), r.get("fighter_b")
        if bm.get("p") and fa and fb:
            out.append({
                "source": f"ufc_r1_{bm.get('market', '').lower()}",
                "sport": "UFC",
                "player_or_matchup": f"{fa} vs {fb}",
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": f"{fa} vs {fb}",
            })

    # F1 qualifying strong edges
    fq = _load(os.path.join(DATA_DIR, "f1_qualifying_predictor.json"))
    for r in (fq.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"f1_quali_{bm.get('market', '').lower()}",
                "sport": "F1",
                "player_or_matchup": r.get("driver"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": fq.get("circuit"),
                # Date the pick to the GP so it survives to qualifying instead of
                # voiding mid-week, and settles against that weekend's grid.
                "game_date": fq.get("event_date"),
            })

    # Golf top-N finish strong edges
    gtop = _load(os.path.join(DATA_DIR, "golf_top_finish_props.json"))
    for r in (gtop.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"golf_{bm.get('market', '').lower()}",
                "sport": "GOLF",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": gtop.get("tournament"),
            })

    # MLB team SB total strong edges
    tsb = _load(os.path.join(DATA_DIR, "mlb_team_sb_total_props.json"))
    for r in (tsb.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_team_sb_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": f"{r.get('team')} ({r.get('matchup')})",
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB first batter retired strong edges
    fbr = _load(os.path.join(DATA_DIR, "mlb_first_batter_retired_props.json"))
    for r in (fbr.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_first_batter_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("pitcher"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB pitcher hits allowed strong edges
    ha = _load(os.path.join(DATA_DIR, "mlb_pitcher_hits_allowed_props.json"))
    for r in (ha.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_h_allowed_{bm.get('market', '').lower()}",
                "projection": r.get("expected_h"),
                "sport": "MLB",
                "player_or_matchup": r.get("pitcher"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB Pitcher ER props strong edges
    er = _load(os.path.join(DATA_DIR, "mlb_pitcher_er_props.json"))
    for r in (er.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_er_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("pitcher"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # WNBA player points strong edges
    wnba_pts = _load(os.path.join(DATA_DIR, "wnba_player_pts_props.json"))
    for r in (wnba_pts.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"wnba_pts_{bm.get('market', '').lower()}",
                "projection": r.get("projected_pts"),
                "sport": "WNBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # NFL player props (model-conviction): pass/rush/rec yds, receptions, anytime
    # TD. Source keyed by stat_type so learning pools across lines; market carries
    # the line for _grade_nfl_pick. Empty off-season; live Week 1.
    nfl_props = _load(os.path.join(DATA_DIR, "nfl_player_props.json"))
    for r in (nfl_props.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nfl_{r.get('stat_type', 'prop')}",
                "sport": "NFL",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                # raw model prob (pre-recalibration) so recalibration.py keeps
                # learning from the model, not from its own output (form_v3)
                "p_predicted": bm.get("p_raw") or bm.get("p"),
                "matchup": r.get("matchup"),
                # Date the pick to its kickoff so it settles vs that day's box
                # score (NFL games are days out, not same-day like MLB props).
                "game_date": r.get("game_date"),
            })

    # Soccer goalscorer props strong edges
    gs = _load(os.path.join(DATA_DIR, "soccer_goalscorer_props.json"))
    for r in (gs.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"soccer_goalscorer_{bm.get('market', '').lower()}",
                "sport": (r.get("league") or "SOCCER").upper(),
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),  # dedup + settle vs the match
            })

    # Soccer cards (yellow + red) strong edges
    cards = _load(os.path.join(DATA_DIR, "soccer_cards_props.json"))
    for r in (cards.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"soccer_cards_{bm.get('market', '').lower()}",
                "sport": (r.get("league") or "SOCCER").upper(),
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),  # dedup + settle vs the match
            })

    # Soccer BTTS (Both Teams To Score) strong edges
    btts = _load(os.path.join(DATA_DIR, "soccer_btts_props.json"))
    for r in (btts.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"soccer_btts_{bm.get('market', '').lower()}",
                "sport": (r.get("league") or "SOCCER").upper(),
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),  # dedup + settle vs the match
            })

    # Soccer total goals over/under (the most-bet soccer market) -> settles via the
    # soccer grader's total-goals branch.
    soc_tot = _load(os.path.join(DATA_DIR, "soccer_total_goals_props.json"))
    for r in (soc_tot.get("strong_edges") or []):
        bm = (r.get("edges_found") or [{}])[0]
        if bm.get("p"):
            out.append({
                "source": f"soccer_total_{bm.get('market', '').lower()}",
                "sport": (r.get("league") or "SOCCER").upper(),
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # Soccer clean sheet (a side concedes 0) -> settles via the soccer grader.
    soc_cs = _load(os.path.join(DATA_DIR, "soccer_clean_sheet_props.json"))
    for r in (soc_cs.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"soccer_clean_sheet_{bm.get('market', '').lower()}",
                "sport": (r.get("league") or "SOCCER").upper(),
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # Soccer corners props strong edges
    sc = _load(os.path.join(DATA_DIR, "soccer_corners_props.json"))
    for r in (sc.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"soccer_corners_{bm.get('market', '').lower()}",
                "sport": (r.get("league") or "SOCCER").upper(),
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # WNBA team alt-totals strong edges
    wnba_alts = _load(os.path.join(DATA_DIR, "wnba_team_alts_props.json"))
    for r in (wnba_alts.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"wnba_alts_{bm.get('market', '').lower()}",
                "sport": "WNBA",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # WNBA player REB/AST strong edges
    wnba_ra = _load(os.path.join(DATA_DIR, "wnba_player_reb_ast_props.json"))
    for r in (wnba_ra.get("strong_reb") or []) + (wnba_ra.get("strong_ast") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"wnba_{bm.get('market', '').lower()}",
                "sport": "WNBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # NBA double-double strong edges
    nba_dd = _load(os.path.join(DATA_DIR, "nba_double_double_props.json"))
    for r in (nba_dd.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_dd_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NBA blocks/steals strong edges
    nba_bs = _load(os.path.join(DATA_DIR, "nba_player_blocks_steals_props.json"))
    for r in (nba_bs.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # NBA team alt-totals strong edges
    nba_alts = _load(os.path.join(DATA_DIR, "nba_team_alts_props.json"))
    for r in (nba_alts.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_alts_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NBA player 3-pointers strong edges
    nba_3pm = _load(os.path.join(DATA_DIR, "nba_player_threes_props.json"))
    for r in (nba_3pm.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_3pm_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # WNBA player 3-pointers strong edges
    wnba_3pm = _load(os.path.join(DATA_DIR, "wnba_player_threes_props.json"))
    for r in (wnba_3pm.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"wnba_3pm_{bm.get('market', '').lower()}",
                "sport": "WNBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # NBA player turnovers strong edges
    nba_tov = _load(os.path.join(DATA_DIR, "nba_player_turnovers_props.json"))
    for r in (nba_tov.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_tov_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # MLB pitcher strikeouts strong edges
    mlb_pk = _load(os.path.join(DATA_DIR, "mlb_pitcher_strikeouts_props.json"))
    for r in (mlb_pk.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_pk_{bm.get('market', '').lower()}",
                "projection": r.get("expected_k"),
                "sport": "MLB",
                "player_or_matchup": r.get("pitcher"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NHL skater SOG strong edges
    nhl_sog = _load(os.path.join(DATA_DIR, "nhl_skater_sog_props.json"))
    for r in (nhl_sog.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nhl_sog_{bm.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NBA player PRA combo strong edges
    nba_pra = _load(os.path.join(DATA_DIR, "nba_player_pra_props.json"))
    for r in (nba_pra.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_pra_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # NHL skater points (G+A) strong edges
    nhl_pts = _load(os.path.join(DATA_DIR, "nhl_skater_points_props.json"))
    for r in (nhl_pts.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nhl_pts_{bm.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NBA player FT attempts strong edges
    nba_fta = _load(os.path.join(DATA_DIR, "nba_player_ft_attempts_props.json"))
    for r in (nba_fta.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_fta_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # Soccer total shots strong edges
    soc_shots = _load(os.path.join(DATA_DIR, "soccer_total_shots_props.json"))
    for r in (soc_shots.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"soccer_total_shots_{bm.get('market', '').lower()}",
                "sport": "SOCCER",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # WNBA player blocks+steals combo strong edges
    wnba_blkstl = _load(os.path.join(DATA_DIR, "wnba_player_blocks_steals_props.json"))
    for r in (wnba_blkstl.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"wnba_blkstl_{bm.get('market', '').lower()}",
                "sport": "WNBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # NBA team total points strong edges
    nba_tt = _load(os.path.join(DATA_DIR, "nba_team_total_props.json"))
    for r in (nba_tt.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_tt_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": f"{r.get('team')} ({r.get('matchup')})",
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NHL goalie shutout strong edges
    nhl_so = _load(os.path.join(DATA_DIR, "nhl_goalie_shutout_props.json"))
    for r in (nhl_so.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nhl_shutout_{bm.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("goalie"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # Tennis match-win strong edges
    tennis_ml = _load(os.path.join(DATA_DIR, "tennis_match_win_props.json"))
    for r in (tennis_ml.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"tennis_ml_{bm.get('market', '').lower()}",
                "sport": "TENNIS",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NHL first-goalscorer strong edges
    nhl_fgs = _load(os.path.join(DATA_DIR, "nhl_first_goalscorer_props.json"))
    for r in (nhl_fgs.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nhl_fgs_{bm.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # Tennis total games strong edges
    tennis_tg = _load(os.path.join(DATA_DIR, "tennis_total_games_props.json"))
    for r in (tennis_tg.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"tennis_games_{bm.get('market', '').lower()}",
                "sport": "TENNIS",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # Tennis set-score strong edges
    tennis_ss = _load(os.path.join(DATA_DIR, "tennis_set_score_props.json"))
    for r in (tennis_ss.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"tennis_sets_{bm.get('market', '').lower()}",
                "sport": "TENNIS",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB batter walks strong edges
    mlb_bw = _load(os.path.join(DATA_DIR, "mlb_batter_walks_props.json"))
    for r in (mlb_bw.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_bw_{bm.get('market', '').lower()}",
                "projection": r.get("expected_walks"),
                "sport": "MLB",
                "player_or_matchup": r.get("batter"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB batter strikeout strong edges
    mlb_bk = _load(os.path.join(DATA_DIR, "mlb_batter_strikeout_props.json"))
    for r in (mlb_bk.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_bk_{bm.get('market', '').lower()}",
                "projection": r.get("expected_k"),
                "sport": "MLB",
                "player_or_matchup": r.get("batter"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB extra-innings strong edges
    mlb_xi = _load(os.path.join(DATA_DIR, "mlb_extra_innings_prop.json"))
    for r in (mlb_xi.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_extras_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NHL goalie wins strong edges
    nhl_gw = _load(os.path.join(DATA_DIR, "nhl_goalie_win_props.json"))
    for r in (nhl_gw.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nhl_gwin_{bm.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("goalie"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # Tennis player aces strong edges
    tennis_aces = _load(os.path.join(DATA_DIR, "tennis_aces_props.json"))
    for r in (tennis_aces.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"tennis_aces_{bm.get('market', '').lower()}",
                "sport": "TENNIS",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB HBP strong edges
    mlb_hbp = _load(os.path.join(DATA_DIR, "mlb_hbp_props.json"))
    for r in (mlb_hbp.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_hbp_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("batter"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NHL puck line strong edges
    nhl_pl = _load(os.path.join(DATA_DIR, "nhl_puck_line_props.json"))
    for r in (nhl_pl.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nhl_pl_{bm.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB run line strong edges
    mlb_rl = _load(os.path.join(DATA_DIR, "mlb_run_line_props.json"))
    for r in (mlb_rl.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_rl_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("matchup"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB pitcher-to-win strong edges
    mlb_pw = _load(os.path.join(DATA_DIR, "mlb_pitcher_win_props.json"))
    for r in (mlb_pw.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_pwin_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("pitcher"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB to-hit-HR yes strong edges
    mlb_hr_yn = _load(os.path.join(DATA_DIR, "mlb_to_hit_hr_yn.json"))
    for r in (mlb_hr_yn.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_hr_yn_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("batter"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NBA triple-double strong edges
    nba_td = _load(os.path.join(DATA_DIR, "nba_triple_double_props.json"))
    for r in (nba_td.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_td_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NHL period totals strong edges
    nhl_pt = _load(os.path.join(DATA_DIR, "nhl_period_totals_props.json"))
    for r in (nhl_pt.get("strong_edges") or []):
        if r.get("p"):
            out.append({
                "source": f"nhl_period_{r.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("matchup"),
                "market": r.get("market"),
                "prob": r.get("p"),
                "fair_american": r.get("fair_odds"),
                "p_predicted": r.get("p"),
                "matchup": r.get("matchup"),
            })

    # NHL goalie saves strong edges
    gs = _load(os.path.join(DATA_DIR, "nhl_goalie_saves_props.json"))
    for r in (gs.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nhl_goalie_saves_{bm.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("goalie"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NHL anytime goal strong edges
    nhl_goal = _load(os.path.join(DATA_DIR, "nhl_anytime_goal_props.json"))
    for r in (nhl_goal.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nhl_{bm.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NHL skater hits/blocks/PIM strong edges
    nhl_hb = _load(os.path.join(DATA_DIR, "nhl_skater_hits_blocks_props.json"))
    for r in (nhl_hb.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nhl_skater_{bm.get('market', '').lower()}",
                "sport": "NHL",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # NBA player rebounds strong edges
    nba_reb = _load(os.path.join(DATA_DIR, "nba_player_rebounds_props.json"))
    for r in (nba_reb.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_reb_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # NBA player assists strong edges
    nba_ast = _load(os.path.join(DATA_DIR, "nba_player_assists_props.json"))
    for r in (nba_ast.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_ast_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # NBA player points strong edges
    nba_pts = _load(os.path.join(DATA_DIR, "nba_player_points_props.json"))
    for r in (nba_pts.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"nba_pts_{bm.get('market', '').lower()}",
                "sport": "NBA",
                "player_or_matchup": r.get("player"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
                "game_date": r.get("game_date"),
            })

    # NBA combo markets (points+assists / points+rebounds / rebounds+assists) ->
    # settle via the basketball grader's _pts_ast / _pts_reb / _reb_ast sentinels.
    for jf, src in (("nba_player_pa_combo_props.json", "nba_pa"),
                    ("nba_player_pr_combo_props.json", "nba_pr"),
                    ("nba_player_ra_combo_props.json", "nba_ra")):
        combo = _load(os.path.join(DATA_DIR, jf))
        for r in (combo.get("strong_edges") or []):
            bm = r.get("best_market") or {}
            if bm.get("p"):
                out.append({
                    "source": f"{src}_{bm.get('market', '').lower()}",
                    "sport": "NBA",
                    "player_or_matchup": r.get("player"),
                    "market": bm.get("market"),
                    "prob": bm.get("p"),
                    "fair_american": bm.get("fair_odds"),
                    "p_predicted": bm.get("p"),
                    "matchup": r.get("matchup"),
                    "game_date": r.get("game_date"),
                })

    # MLB firehose: dormant batter generators (2+ hits / 3+ TB / 1+ RBI) -> settle
    # via the batter grader (the N+ markets now map to hits/tb/rbi lines).
    for jf, src in (("mlb_batter_2plus_hits_props.json", "mlb_2plus_hits"),
                    ("mlb_batter_3plus_tb_props.json", "mlb_3plus_tb"),
                    ("mlb_batter_rbi_props.json", "mlb_rbi_1plus")):
        bp = _load(os.path.join(DATA_DIR, jf))
        for r in (bp.get("strong_edges") or []):
            bm = r.get("best_market") or {}
            if bm.get("p") and (r.get("batter") or r.get("player")):
                out.append({
                    "source": f"{src}_{bm.get('market', '').lower()}",
                    "sport": "MLB",
                    "player_or_matchup": r.get("batter") or r.get("player"),
                    "market": bm.get("market"),
                    "prob": bm.get("p"),
                    "fair_american": bm.get("fair_odds"),
                    "p_predicted": bm.get("p"),
                    "matchup": r.get("matchup"),
                })

    # MLB firehose: alternate game totals -> normalize GAME_TOTAL_OVER_x to the
    # game-line over_x the MLB grader settles against total runs.
    gt = _load(os.path.join(DATA_DIR, "mlb_game_total_alt_props.json"))
    for r in (gt.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        gmm = re.search(r"(over|under)_(\d+(?:\.\d+)?)", (bm.get("market") or "").lower())
        if bm.get("p") and gmm:
            out.append({
                "source": f"mlb_game_total_{(bm.get('market') or '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("matchup"),
                "market": f"{gmm.group(1)}_{gmm.group(2)}",
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # Pitcher walks props strong edges
    walks = _load(os.path.join(DATA_DIR, "mlb_pitcher_walks_props.json"))
    for r in (walks.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_walks_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("pitcher"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # Pitcher outs recorded strong edges
    outs_recs = _load(os.path.join(DATA_DIR, "mlb_pitcher_outs_props.json"))
    for r in (outs_recs.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_outs_{bm.get('market', '').lower()}",
                "sport": "MLB",
                "player_or_matchup": r.get("pitcher"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # MLB Doubles/XBH props strong edges
    db = _load(os.path.join(DATA_DIR, "mlb_doubles_props.json"))
    for r in (db.get("strong_edges") or []):
        bm = r.get("best_market") or {}
        if bm.get("p"):
            out.append({
                "source": f"mlb_xbh_{bm.get('market', '').lower()}",
                "projection": r.get("expected_xbh"),
                "sport": "MLB",
                "player_or_matchup": r.get("batter"),
                "market": bm.get("market"),
                "prob": bm.get("p"),
                "fair_american": bm.get("fair_odds"),
                "p_predicted": bm.get("p"),
                "matchup": r.get("matchup"),
            })

    # HRR (Hits + Runs + RBI) strong 2+ and 3+ edges
    hrr = _load(os.path.join(DATA_DIR, "mlb_hrr_props.json"))
    for r in (hrr.get("strong_edges") or []):
        market = "3_plus_hrr" if "3_PLUS" in (r.get("edge_class") or "") else "2_plus_hrr"
        prob = r.get("p_3_plus") if market == "3_plus_hrr" else r.get("p_2_plus")
        out.append({
            "source": f"mlb_hrr_{market}",
            "projection": r.get("expected_hrr"),
            "sport": "MLB",
            "player_or_matchup": r.get("batter"),
            "market": market,
            "prob": prob,
            "fair_american": r.get("fair_odds_3_plus") if market == "3_plus_hrr" else r.get("fair_odds_2_plus"),
            "p_predicted": prob,
            "matchup": r.get("matchup"),
        })

    # Total Bases strong 2+ TB edges
    tb = _load(os.path.join(DATA_DIR, "mlb_total_bases_props.json"))
    for r in (tb.get("strong_2plus_edges") or []):
        out.append({
            "source": "mlb_total_bases_2plus",
            "projection": r.get("expected_tb"),
            "sport": "MLB",
            "player_or_matchup": r.get("batter"),
            "market": "2_plus_total_bases",
            "prob": r.get("p_2_plus"),
            "fair_american": r.get("fair_odds_2_plus"),
            "p_predicted": r.get("p_2_plus"),
            "matchup": r.get("matchup"),
        })

    # Steal props strong edges
    sp = _load(os.path.join(DATA_DIR, "mlb_steal_props.json"))
    for r in (sp.get("strong_edges") or []):
        out.append({
            "source": "mlb_steal_1plus",
            "sport": "MLB",
            "player_or_matchup": r.get("runner"),
            "market": "1_plus_steal",
            "prob": r.get("p_sb_1_plus"),
            "fair_american": r.get("fair_odds_1_plus_yes"),
            "p_predicted": r.get("p_sb_1_plus"),
            "matchup": r.get("matchup"),
        })

    # Reverse Line Movement (strong = book moved >=6pp against public favorite).
    # DATE-INTEGRITY GATE (2026-09-02): rows must carry game_date (the producer
    # now emits same-day moves only). Undated rows came from series-conflated
    # snapshots -- 75 fake "STRONG RLM" picks entered the ledger unsettleable
    # before this gate; never accept an RLM row that can't name its game's day.
    rlm = _load(os.path.join(DATA_DIR, "reverse_line_movement.json"))
    for r in (rlm.get("strong_only") or []):
        if not r.get("game_date"):
            continue
        out.append({
            "source": "rlm_strong",
            "sport": "MLB",
            "date": r.get("game_date"),
            "player_or_matchup": r.get("matchup"),
            "market": r.get("pick"),  # "HOME ML" or "AWAY ML"
            "prob": None,  # not a prob-based signal, sharp money following
            "fair_american": r.get("current_odds"),
            "rlm_strength": r.get("rlm_strength"),
            "line_delta_pp": r.get("line_delta_pp"),
        })

    # College-football model edges (EXPERIMENTAL, cfb_model_*). Tracked to
    # build a settled record, never featured on a curated board -- the same
    # posture the World Cup desk takes. Every row must carry an event_id and a
    # game_date: the RLM incident (2026-09-02) proved that a source which
    # cannot name the exact game it is betting produces unsettleable picks, so
    # rows without both are dropped here rather than rotting in the ledger.
    cfb = _load(os.path.join(DATA_DIR, "cfb_model.json"))
    for r in (cfb.get("edges") or []):
        if not r.get("event_id") or not r.get("game_date"):
            continue
        out.append({
            "source": "cfb_model",
            "sport": "NCAAF",
            # NOTE: 'game_date' (not 'date') -- the finalizer below pops this key
            # and uses it as the pick's date; a pick that sets 'date' directly
            # gets it overwritten with the snapshot day, which is precisely how
            # a Saturday game ends up filed on the Tuesday it was generated.
            "game_date": r.get("game_date"),
            "event_id": r.get("event_id"),
            "player_or_matchup": r.get("matchup"),
            "market": r.get("market"),   # cfb_model_ml_home / cfb_model_ml_away
            "prob": r.get("calibrated_prob"),
            "p_predicted": r.get("model_prob_raw"),   # RAW, so the learning loop stays non-circular
            "fair_american": r.get("book_american"),  # priced at the REAL book line
            "experimental": True,
        })

    # World Cup 3-way model picks -- the WC desk feeds the learning loop. These
    # are seeded-band model probs (experimental firehose: tracked to train, not
    # featured); families learn fast at 73 group matches in 18 days. Markets use
    # the soccer grader's vocab (HOME_ML/AWAY_ML, OVER_x/UNDER_x, BTTS_YES).
    wcc = _load(os.path.join(DATA_DIR, "worldcup_cards.json"))
    for c in (wcc.get("cards") or []):
        mu = c.get("matchup")
        if not mu:
            continue
        sides = []
        if (c.get("p_home") or 0) >= 0.50:
            sides.append(("HOME_ML", c["p_home"], c.get("fair_home")))
        if (c.get("p_away") or 0) >= 0.50:
            sides.append(("AWAY_ML", c["p_away"], c.get("fair_away")))
        if (c.get("p_over_2_5") or 0) >= 0.55:
            sides.append(("OVER_2.5", c["p_over_2_5"], None))
        if (1 - (c.get("p_over_2_5") or 1)) >= 0.58:
            sides.append(("UNDER_2.5", round(1 - c["p_over_2_5"], 4), None))
        if (c.get("p_btts") or 0) >= 0.56:
            sides.append(("BTTS_YES", c["p_btts"], None))
        for mkt, p, fair in sides:
            out.append({
                "source": f"wc_model_{mkt.lower()}",
                "sport": "WORLDCUP",
                "player_or_matchup": mu,
                "market": mkt,
                "prob": round(float(p), 4),
                "fair_american": fair,
                "p_predicted": round(float(p), 4),
                "matchup": mu,
                "game_date": c.get("date"),
            })

    # MLB favorite-juice gate. The MLB game book is empirically OVERCONFIDENT on
    # heavy favorites: settled picks priced <= -150 realize well under their implied
    # win rate (the <=-200 bucket implies 66.7% but hits ~60% -> -19.8% ROI, ~-547u;
    # the -150..-200 bucket -> -10.6%). Together that is the bulk of the MLB book's
    # losses. Stop placing them. Scoped to sport "MLB" so the profitable MLB-PP
    # player-prop book (heavy favorites that DO cash, +42% ROI) is untouched.
    # MONEYLINES CARRY THE REAL PRICE (2026-10-23). A board that lacked a
    # price filled in a placeholder -110 -- the 10/23 Alpha was MIL ML "@ -110"
    # when DraftKings had MIL -192: a fake +12.9% edge, a win paid +0.91u not
    # +0.52u, and the -150 juice gate never saw a favourite. Every MLB
    # moneyline is now priced from the live DK line (espn_odds) at intake; one
    # with no real line does not enter the ledger.
    _book = (_load(os.path.join(DATA_DIR, "espn_odds.json")).get("by_matchup") or {})
    _priced = []
    for p in out:
        sd = _is_mlb_moneyline_market(p)
        if sd:
            ln = _book.get(str(p.get("matchup") or p.get("player_or_matchup") or "")) or {}
            px = ln.get("ml_home" if sd == "home" else "ml_away")
            if px is None:
                continue                          # unpriced moneyline: not a pick
            p["book_american"] = px
        _priced.append(p)
    out = _priced
    out = [p for p in out if not _is_mlb_juice_favorite(p)]

    # NFL props carry the model rule that PRICED them (judged from 10/23
    # forward -- see prob_calibration.NFL_FORM_V2_FROM).
    _rule = _load(os.path.join(DATA_DIR, "nfl_player_props.json")).get("form_rule") or "form_v1"
    for p in out:
        if str(p.get("sport") or "").upper() == "NFL" and str(p.get("source") or "").startswith("nfl_"):
            p["model_rule"] = _rule

    # NHL: stamp each pick with its GAME's ET date and hold the preseason gate.
    out = _nhl_intake(out)

    # MLB: never ledger a pick on a DEMO matchup. pipeline.py falls back to a
    # hard-coded DEMO_SLATE when the real pull fails; generators that read
    # today.json don't check the tag, so the guard lives at intake.
    _today = _load(os.path.join(DATA_DIR, "today.json"))
    if _today.get("is_demo"):
        _demo = {str(g.get("matchup")) for g in (_today.get("games") or []) if g.get("matchup")}
        _n = len(out)
        out = [p for p in out if not (str(p.get("sport") or "").upper() == "MLB"
                                      and str(p.get("matchup") or p.get("player_or_matchup")) in _demo)]
        if len(out) < _n:
            print(f"[all-picks] dropped {_n - len(out)} MLB pick(s) on the DEMO slate")

    # REAL PRICES (2026-12-26): NHL/NBA picks on a market DraftKings posts in the free ESPN
    # feed (moneyline, main puck line / spread, main game total) carry that price from the
    # moment they are written, on an exact game/side/line match only, and are graded at it.
    # Every other NHL/NBA pick is stamped book_status (why it has no price). NHL/NBA only.
    try:
        import real_prices as _rpx
        _rc = _rpx.attach_intake_prices(out)
        if _rc:
            print(f"  real prices (NHL/NBA): {_rc}")
    except Exception as _e:
        print(f"  [warn] real-price intake skipped: {_e!r}")

    # Stamp all picks with date + ID. A pick may carry its own game_date (e.g. NFL
    # props for a game a few days out) -- settle against THAT date's box score, not
    # the record date. Same prop + same game -> stable pick_id -> deduped, not
    # re-added every day it's generated ahead of kickoff.
    for p in out:
        p["price_provenance"] = _price_provenance(p, at_intake=True)
        p.pop("quote", None)
        game_date = p.pop("game_date", None)
        p["date"] = game_date or date_str
        p["pick_id"] = _pick_id(p["source"], p.get("sport"), p.get("player_or_matchup"), p.get("market"), p["date"])
        p["settled"] = False
        p["result"] = "pending"
        p["payout_units"] = None

    return out


# 2026-27 NHL regular season opened 2026-09-29 (ESPN season type 2). Picks dated
# before it were taken off preseason slates -- see _void_preseason_nhl.
_NHL_2026_OPENER = "2026-09-29"


def _et_day(iso: str) -> str:
    """ESPN UTC kickoff -> the US/Eastern slate date ('' when unparseable)."""
    try:
        d = dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except Exception:
        return ""
    try:
        from zoneinfo import ZoneInfo
        return d.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    except Exception:
        return (d - dt.timedelta(hours=5)).date().isoformat()


def _nhl_intake(out: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Give NHL picks their game's date, and take none on preseason slates.

    The NHL generators price whatever slate nhl_state carries, and when the
    league is idle ESPN serves the NEXT slate -- so a pick made 9/16 on a game
    played days later was stamped 9/16 and graded against "the first game
    within +/-2 days" of the wrong date (found 2026-10-22). Every NHL row
    carries a matchup (full names or 'NSH @ BOS'); resolve it against
    nhl_state's games and set game_date to that game's ET date. Unresolvable
    rows keep the snapshot date (the old behaviour). While nhl_state reports a
    preseason board, NHL picks are dropped: season-baseline projections don't
    price preseason lineups (the NFL gate's reasoning, same structural flaw).
    """
    state = _load(os.path.join(DATA_DIR, "nhl_state.json"))
    if str(state.get("season_status") or "") == "preseason":
        out = [p for p in out if str(p.get("sport") or "").upper() != "NHL"]
    out, dropped = _board_dates(out, "NHL", state, "nhl_historical.json", drop_unmatched=True)
    if dropped:
        print(f"[all-picks] NHL intake: dropped {dropped} pick(s) not on today's board")
    # PRESEASON GATE for NBA/WNBA too (2026-10-23): the same structural flaw as
    # the NFL/NHL preseason picks -- season baselines price rotation players
    # who log garbage-time minutes. While a league's state reports a
    # preseason board, its picks don't enter the ledger.
    for sp, st in (("NBA", "nba_state.json"), ("WNBA", "wnba_state.json")):
        if str(_load(os.path.join(DATA_DIR, st)).get("season_status") or "") == "preseason":
            out = [p for p in out if str(p.get("sport") or "").upper() != sp]
    # NBA/WNBA: same snapshot-date stamping (a WNBA Finals game-line pick made
    # 10/22 for the 10/24 game was dated 10/22). Date them; never drop -- those
    # generators haven't been audited for vocab, so an unmatched pick keeps the
    # old behaviour rather than vanishing.
    for sp, st, hist in (("NBA", "nba_state.json", "historical_nba.json"),
                         ("WNBA", "wnba_state.json", "historical_wnba.json")):
        out, _ = _board_dates(out, sp, _load(os.path.join(DATA_DIR, st)), hist, drop_unmatched=False)
    return out


STARTED_BLOCKED: List[str] = []   # picks on games already live/final at intake
UNPRICED_BLOCKED: List[str] = []  # picks with no real price (placeholder -110) at intake


def _price_provenance(p: Dict[str, Any], at_intake: bool = False) -> Dict[str, Any]:
    """Where the price a pick is graded at came from (2026-11-03, P0).

      A  book_snapshot      a sportsbook price read from a TIMESTAMPED snapshot
                            at pick time (quote.observed_at known)
      B  reconstructed      re-priced later from a pre-game snapshot in git
                            history (ml_reprice seeds; repriced.book / snapshot)
      B  book_untimestamped a sportsbook price stamped at intake whose snapshot
                            time was not recorded (history before 2026-11-03)
      C  model_fair         the model's own fair price -- not a market quote
      C  venue_breakeven    PrizePicks' per-leg break-even (-136)
      C  unpriced           no price at all (voided; never paid)

    A and B are genuine sportsbook prices; C is excluded from any performance
    claim made at sportsbook prices. `inferred` = classified from existing
    fields after the fact (backfill), not stamped at intake."""
    q = p.get("quote") or {}
    rp = p.get("repriced") or {}
    base = {"inferred": not at_intake}
    if rp and p.get("book_american") is not None:
        return dict(base, **{"class": "B", "kind": "reconstructed", "book": rp.get("book") or "draftkings",
                             "observed_at": rp.get("book_snapshot_at"), "reason": str(rp.get("reason") or "")[:120]})
    if p.get("book_american") is not None:
        if q.get("provenance") == "book_snapshot" and q.get("observed_at"):
            return dict(base, **{"class": "A", "kind": "book_snapshot", "book": q.get("book"),
                                 "observed_at": q.get("observed_at"), "snapshot_id": q.get("snapshot_id"),
                                 "event_id": q.get("event_id")})
        return dict(base, **{"class": "B", "kind": "book_untimestamped", "book": q.get("book") or "draftkings",
                             "observed_at": None})
    if str(p.get("market") or "").startswith("PP_") or str(p.get("sport") or "").upper() == "MLB-PP":
        return dict(base, **{"class": "C", "kind": "venue_breakeven", "book": "prizepicks"})
    if p.get("fair_american") is not None:
        return dict(base, **{"class": "C", "kind": "model_fair"})
    return dict(base, **{"class": "C", "kind": "unpriced"})


def _backfill_provenance(rows: List[Dict[str, Any]]) -> int:
    """Stamp `price_provenance` on rows that lack it (inferred), and move a row
    to B/reconstructed when a seed re-prices it later. An intake-stamped A is
    never overwritten except by a re-price (then the original is kept in
    `price_provenance_at_intake`). Idempotent."""
    n = 0
    for p in rows:
        cur = p.get("price_provenance")
        if cur is None:
            p["price_provenance"] = _price_provenance(p)
            n += 1
        elif p.get("repriced") and cur.get("kind") != "reconstructed":
            p.setdefault("price_provenance_at_intake", cur)
            p["price_provenance"] = _price_provenance(p)
            n += 1
    return n


def _block_unpriced(picks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Never ledger a bet with no real price (2026-11-03: 481 settled picks had
    been graded at a placeholder -110 -- the grader's no-price fallback, or a
    board that stamped -110 when its line was missing). A pick needs a book
    price, or a model fair price that is its own (a -110 fair price counts only
    when the model's probability is ~52.4%)."""
    UNPRICED_BLOCKED.clear()
    out = []
    for p in picks:
        b, f = p.get("book_american"), p.get("fair_american")
        bad = False
        if b is None:
            if f is None:
                bad = p.get("prob") is not None or p.get("market") is not None
                # signal-only rows (prob None, e.g. under-alert scores) are priced
                # later from the live board; they are checked again at settle
                bad = bad and p.get("prob") is not None
            elif f == -110:
                try:
                    bad = abs(float(p.get("prob")) - 0.5238) > 0.02
                except (TypeError, ValueError):
                    bad = True
        if bad:
            UNPRICED_BLOCKED.append(p.get("pick_id") or f"{p.get('source')}|{p.get('player_or_matchup')}")
            continue
        out.append(p)
    return out
PAST_DATE_BLOCKED: List[str] = []  # picks whose game date is before today (ET)


def _block_past_dated(picks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """A pick dated before today (US/Eastern) is either logged after its game
    or mis-dated -- neither is a pre-game record (2026-10-29 audit: 103 rows,
    soccer/F1/NHL, recorded a day or more after their game date; none curated).
    Never ledger it."""
    try:
        from zoneinfo import ZoneInfo
        today = dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    except Exception:
        today = (dt.datetime.utcnow() - dt.timedelta(hours=4)).date().isoformat()
    keep = []
    for p in picks:
        d = str(p.get("game_date") or p.get("date") or "")[:10]
        if len(d) == 10 and d < today:
            PAST_DATE_BLOCKED.append(p.get("pick_id"))
            continue
        keep.append(p)
    return keep


# (2026-12-27) DROPPED MARKETS: market-name prefixes the desk stops writing NEW
# picks in, per sport. NBA "alternate home-team total, over" (HOME_TOTAL_OVER_x,
# from nba_team_alts_props via source nba_alts_home_total_over_*) went 228-162,
# -60.2 units over 390 settled picks -- the "alt home-team total overs" split on
# the wins-and-losses / skill-or-luck pages. Scope is deliberately narrow: only
# NBA, only the OVER side of the HOME team total. Unders, away-team totals,
# other alt lines and every other sport (NHL, NFL, WNBA ...) are untouched.
# This gate runs on today's candidates only: picks already in the ledger, their
# grades and the record lines are never edited, voided or regraded.
# UNDO: empty NBA_HOME_OVER_STOP (or set NBA_DROPPED_MARKETS = ()) -- nothing else.
NBA_HOME_OVER_STOP: Tuple[str, ...] = ("HOME_TOTAL_OVER",)
# (2026-12-27, later) NBA TEAM PICKS STOPPED: no NEW NBA team-total pick of any
# kind is written. That is every market the two team programs emit:
#   nba_team_total_props.py  -> source nba_tt_*,   TEAM_PTS_OVER_x / TEAM_PTS_UNDER_x
#   nba_team_alts_props.py   -> source nba_alts_*, HOME_/AWAY_TOTAL_OVER_x / _UNDER_x
# Player props, the NBA game desk (moneyline / spread / game total) and every
# other sport keep logging. The NBA team projections study page is not touched.
# Past and pending team picks keep their rows and grades (intake gate only).
# UNDO: set NBA_TEAM_PICKS_STOP = () -- the home-over stop above stays on its own.
NBA_TEAM_PICKS_STOP: Tuple[str, ...] = (
    "TEAM_PTS_OVER", "TEAM_PTS_UNDER",
    "HOME_TOTAL_UNDER", "AWAY_TOTAL_OVER", "AWAY_TOTAL_UNDER",
)
# (2026-12-27, Brandon) NBA PLAYER PROPS STOPPED: no NEW NBA player-prop pick is written
# (points/rebounds/assists combos, free throws, turnovers, threes, steals, blocks, double/triple
# doubles). They were graded only at the model's own price (no sportsbook price stored); since
# Nov 27 they went 877-470 but -28.8 units at that price. The NBA game desk (ML_*, spreads,
# game totals) and every other sport keep logging. Past and pending props keep rows and grades
# (intake gate only). UNDO: set NBA_PLAYER_PROPS_STOP = () -- the team stops above stay.
NBA_PLAYER_PROPS_STOP: Tuple[str, ...] = (
    "PTS", "REB", "AST", "PRA", "PR", "PA", "RA",
    "FTA", "FTM", "TOV", "3PM", "STEALS", "STL", "BLOCKS", "BLK",
    "DOUBLE_DOUBLE", "TRIPLE_DOUBLE",
)
NBA_DROPPED_MARKETS: Tuple[str, ...] = NBA_HOME_OVER_STOP + NBA_TEAM_PICKS_STOP + NBA_PLAYER_PROPS_STOP
DROPPED_MARKETS_BY_SPORT: Dict[str, Tuple[str, ...]] = {"NBA": NBA_DROPPED_MARKETS}
DROPPED_MARKET_BLOCKED: List[str] = []


def _is_dropped_market(p: Dict[str, Any]) -> bool:
    prefixes = DROPPED_MARKETS_BY_SPORT.get(str(p.get("sport") or "").upper())
    if not prefixes:
        return False
    m = str(p.get("market") or "").upper()
    return any(m == pre or m.startswith(pre + "_") for pre in prefixes)


def _block_dropped_markets(picks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Intake gate: never ledger a NEW pick in a dropped market (see NBA_DROPPED_MARKETS)."""
    DROPPED_MARKET_BLOCKED.clear()
    keep = []
    for p in picks:
        if _is_dropped_market(p):
            DROPPED_MARKET_BLOCKED.append(p.get("pick_id") or f"{p.get('source')}|{p.get('player_or_matchup')}")
            continue
        keep.append(p)
    return keep


def _board_dates(out: List[Dict[str, Any]], sport: str, state: Dict[str, Any],
                 hist_file: str, drop_unmatched: bool):
    """Set game_date on `sport` picks from the live board in `state`.

    A pick's matchup side matches a board team by abbreviation (the board's
    own, or the historical file's abbrev->name map, prefix-tolerant: NJD/NJ,
    TBL/TB), by full name, by a name prefix ('GOL' -> Golden State) or by the
    name's initials ('GSV'). The game must match UNIQUELY. Returns
    (picks, n_dropped); unmatched picks are dropped only when drop_unmatched
    and the board is non-empty."""
    abbrev: Dict[str, str] = {}
    for g in (_load(os.path.join(DATA_DIR, hist_file)).get("games") or []):
        for a, n in ((g.get("away_abbrev"), g.get("away_name") or g.get("away_team")),
                     (g.get("home_abbrev"), g.get("home_name") or g.get("home_team"))):
            if a and n:
                abbrev[str(a).upper()] = str(n)
    board = []
    for g in (state.get("games") or []):
        day = _et_day(g.get("date"))
        if day and g.get("away_team") and g.get("home_team"):
            board.append((day, (g["away_team"], g.get("away_abbrev")), (g["home_team"], g.get("home_abbrev")),
                          str(g.get("state") or "")))

    def _side_ok(x: str, team: Any) -> bool:
        name, ab = team
        u, nl = x.strip().upper(), str(name).lower()
        if not u:
            return False
        if ab and u == str(ab).upper():
            return True
        if u.lower() == nl:
            return True
        mapped = abbrev.get(u)
        if mapped is None and len(u) <= 4:
            hits = {n for k2, n in abbrev.items() if u.startswith(k2) or k2.startswith(u)}
            mapped = hits.pop() if len(hits) == 1 else None
        if mapped and mapped.lower() == nl:
            return True
        if 3 <= len(u) <= 4:
            initials = "".join(w[0] for w in nl.split() if w)
            if nl.startswith(u.lower()) or initials.startswith(u.lower()):
                return True
        return False

    keep, dropped = [], 0
    for p in out:
        if str(p.get("sport") or "").upper() != sport or p.get("game_date"):
            keep.append(p)
            continue
        parts = re.split(r"\s+@\s+", str(p.get("matchup") or ""), maxsplit=1)
        hits = [b for b in board if len(parts) == 2
                and _side_ok(parts[0], b[1]) and _side_ok(parts[1], b[2])]
        if len({b[0] for b in hits}) == 1:
            p["game_date"] = hits[0][0]
            if all(b[3] in ("in", "post") for b in hits):
                # STARTED (2026-10-29): the board keeps live + finished games,
                # and a ledger pass that runs after puck drop would record a
                # pre-game pick as if it were pre-game. Not a pre-game record.
                STARTED_BLOCKED.append(p.get("pick_id"))
                continue
            keep.append(p)
        elif drop_unmatched and board and not hits:
            # Not on today's board = a STALE artifact (during the 9/22-10/22
            # cascade the NHL generators froze, and their old strong_edges were
            # re-added every 5 days as each pending copy voided -- ~20 phantom
            # picks a batch on games that never happened). Never ledger it.
            dropped += 1
        else:
            keep.append(p)          # no board / ambiguous: old behaviour
    return keep, dropped


def _batter_stat_and_threshold(market: str):
    """Map a batter-prop market name -> (gamelog stat field, OVER/UNDER line).

    Uses .5 lines so there are no integer-tie pushes. '1+' style yes/no markets
    become 'over 0.5'; '2+' becomes 'over 1.5'; explicit alt lines keep their
    number. Returns (None, None) for anything we can't confidently grade from
    the box-score fields we actually have (hits/hr/runs/rbi/k/bb/tb) -- e.g.
    extra-base-hit counts (no 2B/3B field) stay un-graded rather than guessed.
    """
    m = (market or "").lower()
    num = re.search(r"(\d+(?:\.\d+)?)", m)
    nval = float(num.group(1)) if num else None
    # "N+"-style alt markets: TB_3PLUS -> tb over 2.5, HITS_2PLUS -> hits over 1.5.
    plus = re.search(r"(\d+)\s*plus", m)
    if plus:
        ln = float(plus.group(1)) - 0.5
        if "tb" in m or "total_base" in m: return ("tb", ln)
        if "hit" in m: return ("hits", ln)
        if "rbi" in m: return ("rbi", ln)
        if "hr" in m or "home_run" in m: return ("hr", ln)
        if "run" in m: return ("runs", ln)
    if "total_base" in m:
        return ("tb", nval if nval is not None else 1.5)
    if "xbh" in m or "extra_base" in m:
        # XBH = 2B + 3B + HR; gradeable now that gamelogs store doubles/triples.
        # NB: the shared `plus` regex misses underscored names ("1_plus_xbh"), so
        # parse N+ here -- otherwise the line reads 1.0 and a 1-XBH night grades
        # as a LOSS on a 1+ bet (caught + auto-corrected on the backfill pass).
        xp = re.search(r"(\d+)[_\s]*plus", m)
        if xp:
            return ("xbh", float(xp.group(1)) - 0.5)
        return ("xbh", nval if nval is not None else 0.5)
    if "hrr" in m:
        return ("hrr", nval if nval is not None else 2.5)
    if "2_plus_hits" in m:
        return ("hits", 1.5)
    if ("to_record_hit" in m) or ("1_plus_hit" in m) or m == "hits":
        return ("hits", 0.5)
    if ("to_hit_hr" in m) or ("1_plus_hr" in m) or m.startswith("hr_") or m == "hr":
        return ("hr", 0.5)
    if ("to_score_run" in m) or ("1_plus_run" in m):
        return ("runs", 0.5)
    if ("1_plus_rbi" in m) or m.startswith("rbi"):
        return ("rbi", 0.5)
    if "walk" in m or "_bb_" in m or m.startswith("bb"):
        return ("bb", 0.5)
    if ("strikeout" in m) or ("k_1plus" in m) or ("_k_" in m):
        return ("k", 0.5)
    return (None, None)


def _grade_batter_prop(market: str, pick: Dict[str, Any], by_name: Dict[str, Any]) -> Optional[str]:
    """Grade a batter box-score prop against player_gamelogs. Returns
    'won'/'lost'/None. Conservative: returns None (leave pending) whenever the
    player, date, or stat can't be matched -- never fabricates a result."""
    field, line = _batter_stat_and_threshold(market)
    if field is None or line is None:
        return None
    prec = by_name.get(_norm_name(pick.get("player_or_matchup")))
    if not prec:
        return None
    m = (market or "").lower()
    # NO / UNDER side bets the player stays UNDER the line.
    is_under = ("under" in m) or m.endswith("_no") or ("_no_" in m)
    for game in (prec.get("games") or []):
        if (game.get("date") or "")[:10] != pick.get("date"):
            continue
        if not game.get("pa"):          # 0 / missing PA -> didn't bat; don't guess
            continue
        if field == "hrr":
            stat = (game.get("hits") or 0) + (game.get("runs") or 0) + (game.get("rbi") or 0)
        elif field == "xbh":
            # Requires the gamelog row to carry 2B/3B (older rows don't -- those
            # stay ungraded rather than guessed from hits alone).
            if game.get("doubles") is None and game.get("triples") is None:
                continue
            stat = (game.get("doubles") or 0) + (game.get("triples") or 0) + (game.get("hr") or 0)
        else:
            stat = game.get(field)
        if stat is None:
            continue
        over_wins = stat > line
        side = "UNDER/NO" if is_under else "OVER/YES"
        # Record the real box-score number that settled this pick so it is
        # independently verifiable (cross-check against any box score).
        pick["outcome"] = {
            "stat": field,
            "actual": stat,
            "line": line,
            "side": side,
            "verify": (f"{pick.get('player_or_matchup')} — {field} = {stat} "
                       f"(line {line}, bet {side}) on {pick.get('date')}"),
        }
        if is_under:
            return "won" if not over_wins else "lost"
        return "won" if over_wins else "lost"
    return None


# ---------------------------------------------------------------------------
# WNBA grading -- the first non-MLB sport wired into settlement, so its picks
# stop voiding unsettled and start feeding the learning loop the way MLB does.
# Player props grade vs wnba_player_gamelogs.json (real box scores); team alt-
# totals vs wnba_historical.json (real finals). Both set a verifiable `outcome`.
# Stat fields are basketball-generic, so NBA plugs into the same graders.
# ---------------------------------------------------------------------------
def _bball_stat(market: str):
    """Parse a basketball market -> (stat, line, side). stat is a gamelog field
    (pts/reb/ast/fg3m/stl/blk/to), a combo sentinel (_blk_stl/_pra/_reb_ast/_dd),
    or a team-total sentinel (_home_total/_away_total)."""
    m = (market or "").lower()
    # DOUBLE_DOUBLE_YES / _NO and TRIPLE_DOUBLE_YES / _NO (2026-12-26 audit): no over/under and no number in
    # the market, so every one of these (new 12/21) parsed with no side and sat pending until it voided as
    # "unsettleable". YES = the count of 10+ categories reaches 2 (3), i.e. over 0.5 on a yes/no reading.
    yn = re.search(r"(double|triple)_double_(yes|no)", m)
    if yn:
        return ("_dd" if yn.group(1) == "double" else "_td"), 0.5, ("over" if yn.group(2) == "yes" else "under")
    side = "under" if "under" in m else ("over" if "over" in m else None)
    # The LINE is the number after over/under (e.g. 3pm_under_3.5 -> 3.5). Never
    # the first digit, or "3PM"/"blk_stl" would be mis-read as the line.
    mnum = re.search(r"(?:over|under)_(\d+(?:\.\d+)?)", m)
    if mnum:
        line = float(mnum.group(1))
    else:
        nums = re.findall(r"\d+(?:\.\d+)?", m)
        line = float(nums[-1]) if nums else None
    if "home_total" in m: stat = "_home_total"
    elif "away_total" in m: stat = "_away_total"
    elif "team_pts" in m or "team_points" in m: stat = "_team_pts"
    elif "fta" in m or "ft_att" in m or "free_throw" in m: stat = "fta"
    elif "3pm" in m or "fg3" in m or "three" in m: stat = "fg3m"
    elif ("blk" in m and "stl" in m) or "blkstl" in m: stat = "_blk_stl"
    elif "pra" in m: stat = "_pra"
    elif ("reb" in m and "ast" in m): stat = "_reb_ast"
    elif "double_double" in m or "_dd_" in m or m.endswith("_dd"): stat = "_dd"
    elif m.startswith("pa_") or "points_assists" in m: stat = "_pts_ast"
    elif m.startswith("pr_") or "points_rebounds" in m: stat = "_pts_reb"
    elif m.startswith("ra_") or "rebounds_assists" in m: stat = "_reb_ast"
    elif "pts" in m or "point" in m: stat = "pts"
    elif "reb" in m: stat = "reb"
    elif "ast" in m: stat = "ast"
    elif "stl" in m or "steal" in m: stat = "stl"
    elif "blk" in m or "block" in m: stat = "blk"
    elif "tov" in m or re.search(r"(^|_)to(_|$)", m): stat = "to"
    else: stat = None
    return stat, line, side


def _bball_value(stat: str, game: Dict[str, Any]):
    if stat == "_blk_stl":
        if game.get("blk") is None and game.get("stl") is None: return None
        return (game.get("blk") or 0) + (game.get("stl") or 0)
    if stat == "_pra":
        if all(game.get(k) is None for k in ("pts", "reb", "ast")): return None
        return (game.get("pts") or 0) + (game.get("reb") or 0) + (game.get("ast") or 0)
    if stat == "_reb_ast":
        if all(game.get(k) is None for k in ("reb", "ast")): return None
        return (game.get("reb") or 0) + (game.get("ast") or 0)
    if stat == "_pts_ast":
        if all(game.get(k) is None for k in ("pts", "ast")): return None
        return (game.get("pts") or 0) + (game.get("ast") or 0)
    if stat == "_pts_reb":
        if all(game.get(k) is None for k in ("pts", "reb")): return None
        return (game.get("pts") or 0) + (game.get("reb") or 0)
    if stat in ("_dd", "_td"):
        if all(game.get(k) is None for k in ("pts", "reb", "ast")): return None
        cats = [game.get(k) or 0 for k in ("pts", "reb", "ast", "stl", "blk")]
        return 1.0 if sum(1 for c in cats if c >= 10) >= (2 if stat == "_dd" else 3) else 0.0
    return game.get(stat)


# First NBA pick date written with the game's US/Eastern date (nba_slate, 2026-11-03 fix): no NBA games fall on
# 11/03 ET, and every pick dated 11/04 is for an 11/04 game. Before it, a late game carried the next UTC day.
_NBA_ET_DATED_FROM = "2026-11-04"


def _bball_game_day(pick: Dict[str, Any], dates: set, games: List[Dict[str, Any]]) -> Optional[str]:
    """Which day's box score settles this basketball pick. Picks were dated by
    the UTC date of tip-off until 2026-11-03 (nba_slate), so a 10 PM ET game
    carries the NEXT day's date. Exact date when it is the only candidate; the
    day before when only it has a game and the pick was recorded by then; when
    both have games, the pick's matchup decides against the finals; else refuse."""
    pd = str(pick.get("date") or "")[:10]
    # (2026-12-26 audit) NBA picks dated from 2026-11-04 carry the game's US/Eastern date (nba_slate._et_day), the
    # same date the box rows use, so the day-before fallback below never applies to them: only the pick date's own
    # row grades. The pick is first tried 12 hours after it was written -- the evening of its game, before that
    # game's box row exists -- and the fallback then read the player's previous-night line whenever the player had
    # played the night before. 80 NBA props from 11/9 to 12/23 were graded that way (54 of those players then sat
    # their own game: no action; tools/restate_nba_prev_day_props.py corrects them). No row on the pick date ->
    # None: the pick waits, and a player who sat never grades (it voids at the 4-day mark).
    if str(pick.get("sport") or "").upper() == "NBA" and pd >= _NBA_ET_DATED_FROM:
        return pd if pd in dates else None
    try:
        prev = (dt.date.fromisoformat(pd) - dt.timedelta(days=1)).isoformat()
    except Exception:
        return pd if pd in dates else None
    rec = str(pick.get("recorded_at") or "")[:10]
    if pd in dates and prev not in dates:
        return pd
    if prev in dates and pd not in dates:
        # (2026-12-26 audit) Not when the pick's own game is a final ON the pick date: the player simply has no
        # row for it (sat out), and the day-before row is another game. (Only reached by WNBA and NBA picks
        # dated before _NBA_ET_DATED_FROM now; later NBA picks never fall back, see above.)
        mu = _norm_bball_matchup(pick.get("matchup") or "")
        if mu and any(str(g.get("date"))[:10] == pd
                      and _norm_bball_matchup(f"{g.get('away_abbrev','')} @ {g.get('home_abbrev','')}") == mu
                      for g in games):
            return None
        return prev if (not rec or rec <= pd) else None
    if pd in dates and prev in dates:
        mu = _norm_bball_matchup(pick.get("matchup") or "")
        hit = {str(g.get("date"))[:10] for g in games
               if str(g.get("date"))[:10] in (pd, prev)
               and _norm_bball_matchup(f"{g.get('away_abbrev','')} @ {g.get('home_abbrev','')}") == mu}
        return hit.pop() if len(hit) == 1 else pd
    return None


def _grade_wnba_prop(pick: Dict[str, Any], by_name: Dict[str, Any],
                     games: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    stat, line, side = _bball_stat(pick.get("market"))
    if stat is None or line is None or side is None or stat in ("_home_total", "_away_total", "_team_pts"):
        return None
    prec = by_name.get(_norm_name(pick.get("player_or_matchup")))
    if not prec:
        # punctuation-tolerant fallback: the generators write 'deaaron fox',
        # the box feed "de'aaron fox" (same key the activity gate uses)
        key = _nfl_key(pick.get("player_or_matchup"))
        prec = next((v for k, v in by_name.items() if _nfl_key(k) == key), None)
    if not prec:
        return None
    day = _bball_game_day(pick, {(g.get("date") or "")[:10] for g in (prec.get("games") or [])}, games or [])
    for game in (prec.get("games") or []):
        if (game.get("date") or "")[:10] != day:
            continue
        val = _bball_value(stat, game)
        if val is None:
            continue
        over_wins = val > line
        won = (not over_wins) if side == "under" else over_wins
        label = stat.lstrip("_")
        pick["outcome"] = {
            "stat": label, "actual": val, "line": line, "side": side.upper(),
            "verify": (f"{pick.get('player_or_matchup')} — {label} = {val} "
                       f"(line {line}, bet {side}) on {day}"),
        }
        return "won" if won else "lost"
    return None


# The model's team vocab and ESPN's box-score vocab disagree on several WNBA
# abbreviations (model CONN/GOL/GSV/WAS vs ESPN CON/GS/WSH). Without this bridge
# every team-total pick for those teams silently failed to match its final and
# voided -- 14 of the 45 pending WNBA picks on 2026-06-10. Both vocabularies
# normalize onto ESPN's form before comparison.
_BBALL_AB_NORM = {"CONN": "CON", "GOL": "GS", "GSV": "GS", "WAS": "WSH", "LAS": "LA",
                  # NBA (2026-12-26 audit): the team-total props write NYK / GSW / SAS / NOP / UTA, ESPN's
                  # finals say NY / GS / SA / NO / UTAH. Without these a pick with the team at home matched
                  # the game by substring and was graded on the AWAY team's score (23 wrong grades since
                  # 10/27), and a pick with the team away never matched and stayed pending.
                  "NYK": "NY", "GSW": "GS", "SAS": "SA", "NOP": "NO", "UTA": "UTAH"}


def _norm_bball_matchup(s: str) -> str:
    parts = [t.strip().upper() for t in (s or "").split("@")]
    return " @ ".join(_BBALL_AB_NORM.get(t, t) for t in parts).lower()


def _grade_wnba_team_total(pick: Dict[str, Any], games: List[Dict[str, Any]]) -> Optional[str]:
    stat, line, side = _bball_stat(pick.get("market"))
    if stat not in ("_home_total", "_away_total", "_team_pts") or line is None or side is None:
        return None
    pom = pick.get("player_or_matchup") or ""
    team_ab = None
    if stat == "_team_pts":
        # 'HOU (BOS @ HOU)' -> team HOU in the BOS @ HOU game (2026-11-03: these
        # parsed as a PLAYER's points and voided 100%)
        mt = re.match(r"\s*([A-Za-z]{2,4})\s*\((.+)\)\s*$", pom)
        if not mt:
            return None
        team_ab, pom = mt.group(1).upper(), mt.group(2)
    league = "NBA" if str(pick.get("sport") or "").upper() == "NBA" else "WNBA"
    sides = [x.strip() for x in pom.split("@")]
    if len(sides) != 2 or not sides[0] or not sides[1]:
        return None
    pd = str(pick.get("date") or "")[:10]
    try:
        days = (pd, (dt.date.fromisoformat(pd) - dt.timedelta(days=1)).isoformat())
    except Exception:
        days = (pd,)
    cands = []
    for g in games:
        if (g.get("date") or "")[:10] not in days:
            continue
        # Each side by the team alias table (codes, full names, nicknames: 'MIAMI HEAT @ LOS ANGELES LAKERS'
        # and 'NYK @ BOS' both resolve). (2026-12-26 audit) Was a substring test on the whole 'awy @ hom'
        # string, so 'lal @ la' sat inside 'lal @ lac' and one game could stand in for another.
        if (_same_team(league, sides[0], g.get("away_abbrev", ""), g.get("away_name", ""))
                and _same_team(league, sides[1], g.get("home_abbrev", ""), g.get("home_name", ""))):
            cands.append(g)
    # UTC-shear dating (see _bball_game_day): the exact day first, the day
    # before only when it is the one candidate
    exact = [g for g in cands if (g.get("date") or "")[:10] == pd]
    if str(pick.get("sport") or "").upper() == "NBA" and pd >= _NBA_ET_DATED_FROM:
        cands = exact                   # (2026-12-26 audit) ET-dated NBA pick: its own date only, as for props
    pick_g = exact[:1] or (cands if len(cands) == 1 else [])
    for g in pick_g:
        if stat == "_team_pts":
            # the named team must be one side of THIS game (by the alias table), else no grade
            if _same_team(league, team_ab, g.get("home_abbrev", ""), g.get("home_name", "")):
                stat_side = "_home_total"
            elif _same_team(league, team_ab, g.get("away_abbrev", ""), g.get("away_name", "")):
                stat_side = "_away_total"
            else:
                return None
        else:
            stat_side = stat
        score = g.get("home_score") if stat_side == "_home_total" else g.get("away_score")
        if score is None:
            continue
        over_wins = score > line
        won = (not over_wins) if side == "under" else over_wins
        which = "home" if stat_side == "_home_total" else "away"
        pick["outcome"] = {
            "final_score": f"{g.get('away_abbrev')} {g.get('away_score')} @ {g.get('home_abbrev')} {g.get('home_score')}",
            "team_total": score, "line": line, "side": side.upper(),
            "verify": (f"{g.get('away_abbrev')} @ {g.get('home_abbrev')}: {which} scored {score} "
                       f"(line {line}, bet {side}) on {str(g.get('date'))[:10]}"),
        }
        return "won" if won else "lost"
    return None


def _grade_ml_by_event_id(pick: Dict[str, Any], games: List[Dict[str, Any]]) -> Optional[str]:
    """(2026-11-14) A moneyline graded ONLY by its ESPN event id: the final with that id, both scores
    present and not level; None otherwise (no matchup / date fallback here)."""
    market = (pick.get("market") or "").upper()
    eid = str(pick.get("event_id") or (pick.get("quote") or {}).get("event_id") or "").strip()
    if market not in ("ML_HOME", "ML_AWAY") or not eid:
        return None
    g = next((x for x in games or [] if str(x.get("id") or "") == eid), None)
    if not g or g.get("home_score") is None or g.get("away_score") is None:
        return None
    try:
        hs, as_ = float(g["home_score"]), float(g["away_score"])
    except (TypeError, ValueError):
        return None
    tie = hs == as_            # (2026-11-16 audit) a level final (an NFL tie) is a push: stake back
    pick["outcome"] = {"final_score": f"{g.get('away_abbrev')} {g['away_score']} @ {g.get('home_abbrev')} {g['home_score']}",
                       "market": market, "matched_by": "event_id",
                       "verify": f"{g.get('away_abbrev')} {g['away_score']} @ {g.get('home_abbrev')} {g['home_score']}: {market}"}
    if tie:
        return "push"
    return "won" if ((hs > as_) if market == "ML_HOME" else (as_ > hs)) else "lost"


def _grade_wnba_pick(pick: Dict[str, Any], by_name: Dict[str, Any],
                     games: List[Dict[str, Any]]) -> Optional[str]:
    # Basketball-generic: also used for NBA (sport == "NBA") with NBA gamelogs.
    # Moneyline (2026-11-11, per-sport leans + any future NBA desk pick): the
    # final score decides, overtime included. Matched by ESPN event id first;
    # the date/teams path takes the nearest game and refuses a tie.
    market = (pick.get("market") or "").upper()
    if market in ("ML_HOME", "ML_AWAY"):
        g = None
        eid = str(pick.get("event_id") or "")
        if eid:
            g = next((x for x in games if str(x.get("id") or "") == eid), None)
        if g is None:
            is_nba = str(pick.get("sport") or "").upper() == "NBA"
            g = _find_nhl_game((pick.get("player_or_matchup") or "").strip(), pick.get("date") or "", games,
                               et_dated_from=_NBA_ET_DATED_FROM if is_nba
                               else "9999-12-31",     # WNBA: always UTC-dated (season ended before ET dating)
                               league="NBA" if is_nba else "WNBA")
        if not g or g.get("home_score") is None or g.get("away_score") is None:
            return None
        hs, as_ = g["home_score"], g["away_score"]
        if hs == as_:
            return None     # not a final
        won = (hs > as_) if market == "ML_HOME" else (as_ > hs)
        pick["outcome"] = {"final_score": f"{g.get('away_abbrev')} {as_} @ {g.get('home_abbrev')} {hs}",
                           "market": market,
                           "verify": f"{g.get('away_abbrev')} {as_} @ {g.get('home_abbrev')} {hs}: {market}"}
        return "won" if won else "lost"
    r = _grade_wnba_team_total(pick, games)
    return r if r is not None else _grade_wnba_prop(pick, by_name, games)


# ---------------------------------------------------------------------------
# NFL / football grading (built ahead of Week 1; validated vs the 2025 season).
# Player props grade vs nfl_player_gamelogs.json (pass/rush/rec yds, TDs, recs,
# anytime-TD = rush_td + rec_td); team totals + game lines vs nfl_historical.json.
# Dispatched by sport == "NFL", same shape as WNBA/NBA.
# ---------------------------------------------------------------------------
def _fb_stat(source: str, market: str):
    """Parse a football market (+ source as hint) -> (stat, line, side). stat is
    a gamelog field (pass_yds/pass_cmp/pass_td/pass_int/rush_yds/rush_att/rush_td/
    rec/rec_yds/rec_td/longest_reception/longest_rush/anytime_td) or a team-total
    sentinel (_home_total/_away_total)."""
    s = ((source or "") + " " + (market or "")).lower()
    if "under" in s: side = "under"
    elif "over" in s: side = "over"
    elif re.search(r"(^|[_ ])no([_ ]|$)", s): side = "under"
    elif "yes" in s: side = "over"
    else: side = None
    # anytime touchdown is a yes/no on the 0.5 line.
    if ("anytime_td" in s or "anytime_touchdown" in s or "to_score_td" in s
            or "td_scorer" in s or "anytime_scorer" in s):
        return "anytime_td", 0.5, (side or "over")
    if "home_total" in s: stat = "_home_total"
    elif "away_total" in s: stat = "_away_total"
    elif "longest_rec" in s or "longest_reception" in s: stat = "longest_reception"
    elif "longest_rush" in s or "longest_carry" in s: stat = "longest_rush"
    elif "pass_yd" in s or "passing_yard" in s: stat = "pass_yds"
    elif "rush_yd" in s or "rushing_yard" in s: stat = "rush_yds"
    elif "rec_yd" in s or "receiving_yard" in s: stat = "rec_yds"
    elif "pass_td" in s or "passing_td" in s: stat = "pass_td"
    elif "interception" in s or "pass_int" in s: stat = "pass_int"
    elif "rush_att" in s or "carries" in s or "rushing_attempt" in s: stat = "rush_att"
    elif "completion" in s or "pass_cmp" in s: stat = "pass_cmp"
    elif "reception" in s or "catches" in s or re.search(r"(^|[_ ])rec([_ ]|$)", s): stat = "rec"
    else: stat = None
    mnum = re.search(r"(?:over|under)_(\d+(?:\.\d+)?)", s)
    if mnum:
        line = float(mnum.group(1))
    else:
        nums = re.findall(r"\d+(?:\.\d+)?", s)
        line = float(nums[-1]) if nums else None
    return stat, line, side


def _grade_cfb_pick(pick: Dict[str, Any],
                    games: List[Dict[str, Any]]) -> Optional[str]:
    """Grade a college-football GAME LINE against real finals.

    Settles by ESPN EVENT ID first (cfb_model stamps `event_id` on every pick),
    which is immune to the two date bugs that have bitten this repo: UTC shear
    moving a night game to the next calendar day, and matchup+date being
    ambiguous. The date path is only a fallback for older rows, and it accepts
    a +/-1 day window ONLY when exactly one game matches -- safe in college
    football because a team plays once a week, so a matchup cannot recur
    within a day of itself. Ambiguity returns None (never guess).

    Markets: cfb_model_ml_home / cfb_model_ml_away (contains ml_home/ml_away).
    """
    m = (pick.get("market") or "").lower()
    if "ml_home" not in m and "ml_away" not in m:
        return None            # v1 prices moneylines only

    eid = str(pick.get("event_id") or "")
    g = None
    if eid:
        g = next((x for x in games if str(x.get("id") or "") == eid), None)
    if g is None:
        matchup = (pick.get("player_or_matchup") or "").strip().lower()
        pdate = str(pick.get("date") or "")[:10]
        cands = []
        for x in games:
            if x.get("home_score") is None:
                continue
            g_mu = f"{x.get('away_abbrev','')} @ {x.get('home_abbrev','')}".lower()
            if matchup != g_mu:
                continue
            gd = str(x.get("date") or "")[:10]
            if gd == pdate:
                cands.append(x)
            elif pdate:
                try:
                    if abs((dt.date.fromisoformat(gd)
                            - dt.date.fromisoformat(pdate)).days) <= 1:
                        cands.append(x)
                except Exception:
                    pass
        if len(cands) != 1:
            return None        # zero or ambiguous -> refuse to grade
        g = cands[0]

    if not g or g.get("home_score") is None:
        return None
    hs = g.get("home_score") or 0
    as_ = g.get("away_score") or 0
    if hs == as_:
        return "push"
    a_ab, h_ab = g.get("away_abbrev", ""), g.get("home_abbrev", "")
    pick["outcome"] = {
        "final_score": f"{a_ab} {as_} @ {h_ab} {hs}",
        "verify": (f"{a_ab} @ {h_ab}: final {as_}-{hs} on {str(g.get('date'))[:10]}"
                   f"{' (ESPN event ' + str(g.get('id')) + ')' if g.get('id') else ''}"),
    }
    if "ml_home" in m:
        return "won" if hs > as_ else "lost"
    return "won" if as_ > hs else "lost"


# NFL abbreviation variants seen across ESPN / DK / our desks.
_NFL_ALIAS = {"WAS": "WSH", "JAC": "JAX", "LA": "LAR", "STL": "LAR",
              "OAK": "LV", "SD": "LAC", "ARZ": "ARI", "NWE": "NE", "GNB": "GB",
              "KAN": "KC", "NOR": "NO", "SFO": "SF", "TAM": "TB"}


def _nfl_ab(x: Any) -> str:
    a = str(x or "").strip().upper()
    return _NFL_ALIAS.get(a, a)


def _pick_event_id(pick: Dict[str, Any]) -> str:
    return str(pick.get("event_id") or (pick.get("quote") or {}).get("event_id") or "").strip()


def _find_nfl_game(pick: Dict[str, Any],
                   games: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The final for an NFL game-level pick, or None (never a guess).

    2026-11-03: settles by ESPN EVENT ID first -- every desk pick carries one.
    This used to match `matchup in g_mu or g_mu in matchup` on the exact date
    and take the FIRST hit: an empty matchup matched every game ("" is in any
    string), a substring could match the wrong team, and a pick dated by its
    UTC kickoff missed its ET-dated final. Fallback (older rows, or a finals
    row without an id): both sides equal after aliasing, date exact or +/-1
    day, and exactly ONE candidate -- NFL teams play once a week, so two
    candidates means bad data and we refuse to grade.
    If the event id resolves to a game whose teams don't match the pick's
    matchup, that is a data error -> None.
    """
    matchup = (pick.get("player_or_matchup") or "").strip()
    parts = [x.strip() for x in matchup.split("@")]
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    pa, ph = _nfl_ab(parts[0]), _nfl_ab(parts[1])

    def _sides_ok(g):
        return _nfl_ab(g.get("away_abbrev")) == pa and _nfl_ab(g.get("home_abbrev")) == ph

    eid = _pick_event_id(pick)
    if eid:
        hit = [g for g in games if str(g.get("id") or "") == eid
               and g.get("home_score") is not None]
        if hit:
            return hit[0] if _sides_ok(hit[0]) else None
    try:
        pd0 = dt.date.fromisoformat(str(pick.get("date") or "")[:10])
    except Exception:
        return None
    cands, seen = [], set()
    for g in games:
        if g.get("home_score") is None or not _sides_ok(g):
            continue
        if eid and g.get("id") and str(g.get("id")) != eid:
            continue        # a different game between the same teams
        try:
            off = abs((dt.date.fromisoformat(str(g.get("date"))[:10]) - pd0).days)
        except Exception:
            continue
        key = (str(g.get("date"))[:10], g.get("home_score"), g.get("away_score"))
        if off <= 1 and key not in seen:     # the same final in two feeds = one game
            seen.add(key)
            cands.append(g)
    return cands[0] if len(cands) == 1 else None


def _grade_nfl_pick(pick: Dict[str, Any], by_name: Dict[str, Any],
                    games: List[Dict[str, Any]]) -> Optional[str]:
    m = (pick.get("market") or "").lower()
    matchup = (pick.get("player_or_matchup") or "").strip().lower()
    # Full-game moneyline / total -> grade vs the final score. A bare "over_X" is
    # only a game total when the subject is a game ("@" in the matchup); a player
    # prop whose stat lives in the source falls through to _fb_stat below.
    if ("ml_home" in m or "ml_away" in m
            or ("@" in matchup and re.fullmatch(r"(over|under)_\d+(?:\.\d+)?", m) is not None)):
        for g in [x for x in [_find_nfl_game(pick, games)] if x]:
            hs = g.get("home_score") or 0; aws = g.get("away_score") or 0; total = hs + aws
            if "over_" in m or "under_" in m:
                try: line = float(m.split("_")[-1])
                except Exception: return None
                if total == line: result = "push"
                elif (("over_" in m) == (total > line)): result = "won"
                else: result = "lost"
            # (2026-11-16 audit) an NFL tie is a PUSH on the moneyline (stake back), not a loss
            elif hs == aws: result = "push"
            elif "ml_home" in m: result = "won" if hs > aws else "lost"
            else: result = "won" if aws > hs else "lost"
            pick["outcome"] = {"final_score": f"{g.get('away_abbrev')} {aws} @ {g.get('home_abbrev')} {hs}",
                               "total_points": total,
                               "verify": f"{g.get('away_abbrev')} @ {g.get('home_abbrev')}: final {aws}-{hs} (total {total}) on {str(g.get('date'))[:10]}"
                                         + (f" (ESPN event {g.get('id')})" if g.get("id") else "")}
            return result
        return None

    stat, line, side = _fb_stat(pick.get("source"), pick.get("market"))
    if stat is None or line is None or side is None:
        return None
    # Team totals -> vs the team's final score.
    if stat in ("_home_total", "_away_total"):
        for g in [x for x in [_find_nfl_game(pick, games)] if x]:
            score = g.get("home_score") if stat == "_home_total" else g.get("away_score")
            if score is None: continue
            over_wins = score > line
            won = (not over_wins) if side == "under" else over_wins
            which = "home" if stat == "_home_total" else "away"
            pick["outcome"] = {"final_score": f"{g.get('away_abbrev')} {g.get('away_score')} @ {g.get('home_abbrev')} {g.get('home_score')}",
                               "team_total": score, "line": line, "side": side.upper(),
                               "verify": f"{g.get('away_abbrev')} @ {g.get('home_abbrev')}: {which} scored {score} (line {line}, bet {side}) on {pick.get('date')}"}
            return "won" if won else "lost"
        return None
    # Player prop -> vs the box-score line.
    # NFL MATCHING FIXES (2026-10-22), each found by replaying the 325 picks
    # voided during the 9/22-10/22 outage:
    #  * NAME SUFFIXES: ESPN box names carry "Jr."/"Sr."/"III" ("brian robinson
    #    jr.") while the props desk keys "brian robinson" -- 31 box names, never
    #    matchable. Both sides now compare suffix-stripped.
    #  * DATE: props were stamped with the UTC kickoff date, box rows with the ET
    #    slate date, so every night game missed by one day. NFL teams play once a
    #    week, so the nearest row within +/-1 day is unambiguous.
    #  * PLAYED BUT NO LINE: a player in the box who has no receiving/rushing
    #    entry recorded none of it (a WR with 0 catches) -> 0, as a book settles.
    #  * HYPHENS: the props desk keys "jaxon smithnjigba" / "amonra st brown";
    #    ESPN's box keeps "Smith-Njigba" / "Amon-Ra" -- 0 of their props had
    #    ever graded. Hyphens are stripped on both sides too.
    def _nfl_norm(nm):
        nm = re.sub(r"[.'’-]", "", str(nm or "").lower()).strip()
        return re.sub(r"\s+(jr|sr|ii|iii|iv|v)$", "", nm).strip()
    prec = by_name.get(matchup)
    if not prec:
        want = _nfl_norm(matchup)
        prec = next((v for k, v in by_name.items() if _nfl_norm(k) == want), None)
    if not prec:
        return None
    try:
        pd0 = dt.date.fromisoformat(str(pick.get("date"))[:10])
    except Exception:
        return None
    cands = []
    for game in (prec.get("games") or []):
        try:
            off = abs((dt.date.fromisoformat(str(game.get("date"))[:10]) - pd0).days)
        except Exception:
            continue
        if off <= 1:
            cands.append((off, game))
    cands.sort(key=lambda x: x[0])
    _ZERO_OK = {"rec", "rec_yds", "rec_td", "targets", "longest_reception",
                "rush_yds", "rush_att", "rush_td", "longest_rush", "anytime_td"}
    for _off, game in cands[:1]:
        val = game.get(stat)
        if val is None:
            if stat not in _ZERO_OK:
                continue        # e.g. a passing prop for a player with no passing line
            val = 0
        over_wins = val > line
        won = (not over_wins) if side == "under" else over_wins
        pick["outcome"] = {"stat": stat, "actual": val, "line": line, "side": side.upper(),
                           "verify": f"{pick.get('player_or_matchup')} — {stat} = {val} (line {line}, bet {side}) on {pick.get('date')}"}
        return "won" if won else "lost"
    return None


# ---- Individual / match sports: golf, tennis, UFC (simple-outcome graders) ----
def _last(name: str) -> str:
    """Last token of a name, lowercased -- for fuzzy match across name variants."""
    toks = (name or "").strip().lower().replace(".", "").split()
    return toks[-1] if toks else ""


def _names_match(a: str, b: str) -> bool:
    """True if two player names refer to the same person (full eq or last-name eq)."""
    a, b = (a or "").strip().lower(), (b or "").strip().lower()
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    return _last(a) == _last(b) and len(_last(a)) >= 3


def _grade_golf_pick(pick: Dict[str, Any], tournaments: List[Dict[str, Any]]) -> Optional[str]:
    """TOP_N / MAKE_CUT / MISS_CUT / WIN vs a tie-aware finish position."""
    market = (pick.get("market") or "").lower()
    player = (pick.get("player_or_matchup") or "").strip().lower()
    tname = (pick.get("matchup") or "").strip().lower()
    pdate = pick.get("date") or ""
    if not player:
        return None
    # Find the tournament: name match first, then date-window containing the player.
    cand = None
    for t in tournaments:
        tn = (t.get("name") or "").lower()
        if tname and (tname == tn or tname in tn or tn in tname):
            cand = t
            break
    if cand is None:
        for t in tournaments:
            sd, ed = t.get("start_date") or "", t.get("end_date") or t.get("start_date") or ""
            if sd and ed and sd <= pdate <= ed and player in (t.get("results") or {}):
                cand = t
                break
    if cand is None:
        return None
    res = (cand.get("results") or {}).get(player)
    if not res:  # try fuzzy (last-name) match within the tournament field
        res = next((v for v in (cand.get("results") or {}).values()
                    if _names_match(player, v.get("player", ""))), None)
    if not res:
        return None
    pos, made = res.get("position"), res.get("made_cut")
    if "make_cut" in market or "made_cut" in market:
        won = bool(made)
    elif "miss_cut" in market or "missed_cut" in market:
        won = not made
    elif market in ("win", "winner", "outright") or "outright" in market:
        won = made and pos == 1
    else:
        mm = re.search(r"top[_ ]?(\d+)", market)
        if not mm:
            return None
        won = bool(made) and pos <= int(mm.group(1))
    disp = f"T{pos}" if made else "MC"
    pick["outcome"] = {"tournament": cand.get("name"), "finish": disp, "to_par": res.get("to_par"),
                       "market": pick.get("market"),
                       "verify": f"{res.get('player')} finished {disp} ({res.get('to_par')}) at "
                                 f"{cand.get('name')} — {pick.get('market')}"}
    return "won" if won else "lost"


def _grade_tennis_pick(pick: Dict[str, Any], matches: List[Dict[str, Any]]) -> Optional[str]:
    """ML_PLAYER1/2 (match winner) or TOTAL_GAMES_OVER/UNDER_X vs the match result."""
    market = (pick.get("market") or "").upper()
    mu = (pick.get("player_or_matchup") or pick.get("matchup") or "")
    parts = re.split(r"\s+vs\.?\s+", mu, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2:
        return None
    p1, p2 = parts[0].strip(), parts[1].strip()
    match = None
    for m in matches:
        n1, n2 = m.get("p1", ""), m.get("p2", "")
        if ((_names_match(p1, n1) and _names_match(p2, n2)) or
                (_names_match(p1, n2) and _names_match(p2, n1))):
            match = m
            break
    if match is None:
        return None
    winner = match.get("winner") or ""
    if market.startswith("ML_PLAYER1") or market == "ML_P1":
        won = _names_match(p1, match.get("winner_name") or winner)
    elif market.startswith("ML_PLAYER2") or market == "ML_P2":
        won = _names_match(p2, match.get("winner_name") or winner)
    elif "TOTAL_GAMES" in market:
        mm = re.search(r"(\d+(?:\.\d+)?)", market)
        if not mm:
            return None
        line, tot = float(mm.group(1)), match.get("total_games")
        if tot is None:
            return None
        won = (tot > line) if "OVER" in market else (tot < line)
    else:
        return None
    pick["outcome"] = {"match": f"{match.get('p1')} vs {match.get('p2')}",
                       "winner": match.get("winner_name"), "sets": match.get("sets"),
                       "total_games": match.get("total_games"), "market": pick.get("market"),
                       "verify": f"{match.get('winner_name')} won {match.get('sets')} "
                                 f"({match.get('total_games')} games) — {pick.get('market')}"}
    return "won" if won else "lost"


def _grade_ufc_pick(pick: Dict[str, Any], fights: List[Dict[str, Any]]) -> Optional[str]:
    """Reliable-from-scoreboard markets only: fight winner (ML) + first-round
    finish (ended in round 1). Strike/TD-count props need a fighter-stats feed
    (not in the scoreboard) -> left unsettled rather than mis-graded."""
    market = (pick.get("market") or "").upper()
    subj = (pick.get("player_or_matchup") or "")
    mu = (pick.get("matchup") or "")
    # Locate the fight (by either fighter name appearing, from subj or matchup).
    fight = None
    for f in fights:
        f1, f2 = f.get("f1", ""), f.get("f2", "")
        hay = f"{subj} {mu}"
        if (_names_match(subj, f1) or _names_match(subj, f2)
                or (_last(f1) and _last(f1) in hay.lower())
                or (_last(f2) and _last(f2) in hay.lower())):
            fight = f
            break
    if fight is None:
        return None
    rnd = fight.get("round")
    winner = fight.get("winner_name") or ""
    if "R1_FINISH" in market or "FIRST_ROUND_FINISH" in market or "ROUND_1_FINISH" in market:
        is_yes = "NO" not in market
        r1 = (rnd == 1)
        won = r1 if is_yes else (not r1)
    elif "ML" in market or market in ("WIN", "WINNER", "MONEYLINE"):
        won = _names_match(subj, winner)
    else:
        return None  # strikes/TD/method/rounds props: no reliable feed -> skip
    pick["outcome"] = {"fight": f"{fight.get('f1')} vs {fight.get('f2')}", "winner": winner,
                       "ended_round": rnd, "market": pick.get("market"),
                       "verify": f"{winner} def. opponent (ended R{rnd}) — {pick.get('market')}"}
    return "won" if won else "lost"


def _grade_f1_pick(pick: Dict[str, Any], events: List[Dict[str, Any]]) -> Optional[str]:
    """POLE / TOP_N (qualifying grid) or PODIUM / WIN (race finish) vs a driver's
    finishing position. The qualifying predictor leaves matchup='Unknown', so the
    pick is matched to its Grand Prix by date (the session falls a few days after
    the prediction is recorded)."""
    market = (pick.get("market") or "").upper()
    source = (pick.get("source") or "").lower()
    driver = (pick.get("player_or_matchup") or "").strip().lower()
    pdate = pick.get("date") or ""
    if not driver or not pdate:
        return None
    is_race = ("podium" in source or "race" in source or "win" in source
               or market in ("PODIUM", "WIN", "WINNER"))
    sess_key, date_key = ("race", "race_date") if is_race else ("qual", "qual_date")

    def _lookup(ev):
        results = ev.get(sess_key) or {}
        return results.get(driver) or next(
            (v for v in results.values() if _names_match(driver, v.get("driver", ""))), None)

    # Match the GP whose session date is nearest to (and not well before) the pick.
    cand, res, best = None, None, 99
    for ev in events:
        rel = ev.get(date_key) or ev.get("event_date") or ""
        if not rel:
            continue
        try:
            delta = (dt.date.fromisoformat(rel) - dt.date.fromisoformat(pdate)).days
        except Exception:
            continue
        if -2 <= delta <= 7 and abs(delta) < best:
            r = _lookup(ev)
            if r:
                cand, res, best = ev, r, abs(delta)
    if cand is None or not res:
        return None
    pos = res["position"]
    if "POLE" in market or market in ("WIN", "WINNER"):
        won = pos == 1
    elif "PODIUM" in market:
        won = pos <= 3
    else:
        mm = re.search(r"top[_ ]?(\d+)", market.lower())
        if not mm:
            return None
        won = pos <= int(mm.group(1))
    sess = "race" if is_race else "qualifying"
    pick["outcome"] = {"event": cand.get("name"), "session": sess, "position": pos,
                       "market": pick.get("market"),
                       "verify": f"{res.get('driver')} {sess} P{pos} at {cand.get('name')} — {pick.get('market')}"}
    return "won" if won else "lost"


_TEAM_DROP = {"fc", "sc", "afc", "cf", "club", "de", "the", "city", "town", "united"}


def _team_tokens(s: str):
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return set(t for t in s.split() if len(t) > 1)


def _team_match(a: str, b: str) -> bool:
    """Same club across naming variants, without collapsing Man United vs Man City.
    Both names are ESPN-sourced so usually identical; allow subset + >=2 shared
    distinctive tokens (drops generic suffixes like 'United'/'City' that alone
    must not decide a match)."""
    ta, tb = _team_tokens(a), _team_tokens(b)
    if not ta or not tb:
        return False
    if ta == tb or ta <= tb or tb <= ta:
        return True
    if len(ta & tb) >= 2:
        return True
    distinct = (ta & tb) - _TEAM_DROP   # a shared *distinctive* token (not 'city'/'united')
    return len(distinct) >= 1 and (ta <= tb or tb <= ta or len(ta ^ tb) <= 1)


def _find_soccer_match(away: str, home: str, pdate: str, matches: List[Dict[str, Any]]):
    """Match a pick's game to a result by team names + a forward date window
    (soccer picks are recorded a few days before kickoff)."""
    best = None
    for m in matches:
        try:
            delta = (dt.date.fromisoformat(m.get("date") or "") - dt.date.fromisoformat(pdate)).days
        except Exception:
            continue
        if not (-2 <= delta <= 6):
            continue
        if ((_team_match(away, m.get("away", "")) and _team_match(home, m.get("home", ""))) or
                (_team_match(away, m.get("home", "")) and _team_match(home, m.get("away", "")))):
            if best is None or abs(delta) < best[0]:
                best = (abs(delta), m)
    return best[1] if best else None


def _grade_soccer_pick(pick: Dict[str, Any], matches: List[Dict[str, Any]]) -> Optional[str]:
    """BTTS, total cards, anytime goalscorer, match result/totals vs a real result."""
    market = (pick.get("market") or "").upper()
    source = (pick.get("source") or "").lower()
    subj = (pick.get("player_or_matchup") or "")
    mu = (pick.get("matchup") or "")
    pdate = pick.get("date") or ""
    # The game string is whichever field is "Away @ Home"; the other (for a
    # goalscorer prop) is the player.
    game = mu if "@" in mu else subj
    parts = re.split(r"\s+@\s+|\s+vs\.?\s+", game, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2:
        return None
    away, home = parts[0].strip(), parts[1].strip()
    m = _find_soccer_match(away, home, pdate, matches)
    if not m:
        return None
    hs, aws, cards = m["home_score"], m["away_score"], m["total_cards"]
    detail = f"{m['away']} {aws}-{hs} {m['home']}"
    if "BTTS" in market or "btts" in source:
        both = hs > 0 and aws > 0
        won = both if ("NO" not in market) else (not both)
        verify = f"{detail}: both scored = {both}"
    elif "CARD" in market or "cards" in source:
        mm = re.search(r"(\d+(?:\.\d+)?)", market)
        if not mm:
            return None
        line = float(mm.group(1))
        won = (cards < line) if "UNDER" in market else (cards > line)
        verify = f"{detail}: {cards} cards (line {line})"
    elif "ANYTIME_GOAL" in market or "goalscorer" in source or "scorer" in source:
        scored = any(_names_match(subj, s) for s in (m.get("scorers") or []))
        won = scored  # ANYTIME_GOAL is a YES bet
        verify = f"{detail}: {subj} {'scored' if scored else 'did not score'}"
    elif "CLEAN_SHEET" in market:
        side_home = market.startswith("HOME")
        kept = (aws == 0) if side_home else (hs == 0)   # that side conceded zero
        won = kept if ("NO" not in market) else (not kept)
        verify = f"{detail}: {'home' if side_home else 'away'} clean sheet = {kept}"
    elif "ml_home" in source or market in ("HOME", "HOME_ML"):
        won = hs > aws
        verify = f"{detail}: home {'won' if won else 'did not win'}"
    elif "ml_away" in source or market in ("AWAY", "AWAY_ML"):
        won = aws > hs
        verify = f"{detail}: away {'won' if won else 'did not win'}"
    elif re.search(r"(over|under)_(\d+(?:\.\d+)?)", market.lower()):
        mm = re.search(r"(over|under)_(\d+(?:\.\d+)?)", market.lower())
        line = float(mm.group(2))
        won = (m["total_goals"] > line) if mm.group(1) == "over" else (m["total_goals"] < line)
        verify = f"{detail}: {m['total_goals']} goals (line {line})"
    else:
        return None
    pick["outcome"] = {"final_score": detail, "total_cards": cards, "total_goals": m["total_goals"],
                       "scorers": m.get("scorers"), "market": pick.get("market"),
                       "verify": f"{verify} — {pick.get('market')}"}
    return "won" if won else "lost"


def _nhl_stat(source: str, market: str) -> Optional[str]:
    s = ((source or "") + " " + (market or "")).lower()
    if "hits" in s or "hit_" in s or "_hits" in s: return "hits"
    if "block" in s: return "blocks"
    if "shots" in s or "sog" in s: return "shots"
    if "assist" in s: return "assists"
    if "point" in s: return "points"
    if "goal" in s and "goalie" not in s: return "goals"
    return None


def _find_nhl_game(matchup: str, pdate: str, games: List[Dict[str, Any]],
                   et_dated_from: Optional[str] = None, league: str = "NHL"):
    """The final for this matchup that settles a pick dated `pdate`. (2026-12-26 audit) Only the game ON the
    pick date, or -- for a pick dated before `et_dated_from` (default _NHL_ET_DATED_FROM), when picks still
    carried the runner's UTC date -- the day before; never a later game, never a guess between two.
    Teams match by the explicit alias table in team_aliases (`league` = NHL / NBA / WNBA), never by part of a
    name: the old substring test read "LA" inside "New York Islanders" / "Philadelphia Flyers", "TOR" inside
    "Ottawa Senators" and "FLA" inside "Calgary Flames", and graded picks off another game (2026-12-26 audit)."""
    parts = re.split(r"\s+@\s+|\s+vs\.?\s+", matchup or "", maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2:
        return None
    away, home = parts[0].strip(), parts[1].strip()
    if not away or not home:
        return None
    pdate = str(pdate or "")[:10]
    allowed = (0,) if pdate >= (et_dated_from or _NHL_ET_DATED_FROM) else (0, 1)
    # Nearest date wins (2026-10-22): the old loop returned the FIRST game
    # within +/-2 days in list order, so a home-and-home pair could grade a
    # pick on the other night. Equal-distance candidates -> None (never guess).
    best, best_d, tie = None, 99, False
    for g in games:
        try:
            gap = (dt.date.fromisoformat(pdate) - dt.date.fromisoformat((g.get("date") or "")[:10])).days
        except Exception:
            continue
        if gap not in allowed:          # gap = days the game is BEFORE the pick date; a later game never counts
            continue
        # NHL pick matchups use full team names or codes; the game carries both the full name and the abbrev.
        away_ok = _same_team(league, away, g.get("away_abbrev", ""), g.get("away_name", ""))
        home_ok = _same_team(league, home, g.get("home_abbrev", ""), g.get("home_name", ""))
        if away_ok and home_ok:
            if gap < best_d:
                best, best_d, tie = g, gap, False
            elif gap == best_d and g is not best and g.get("date") != (best or {}).get("date"):
                tie = True
    return None if tie else best



# First NHL pick date stamped with its game's US/Eastern date (_nhl_intake, 2026-10-22 evening). Before it, picks
# carried the runner's UTC date, so a late game could sit a day before the pick's date.
_NHL_ET_DATED_FROM = "2026-10-23"


def _pick_day_row(prec: Optional[Dict[str, Any]], pick: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """(2026-12-26 audit) The player's box row that settles this NHL pick: the row ON the pick date; for a
    legacy pick (dated before _NHL_ET_DATED_FROM, UTC-dated) the day before when the pick date has none. Never
    a later game: replaces _nearest_row, which (with the rows before the pick dropped) graded a player who sat
    on 12/22 off his 12/24 game. Pass rows already filtered by _rows_not_before_pick."""
    if not prec:
        return None
    pdate = str(pick.get("date") or "")[:10]
    try:
        prev = (dt.date.fromisoformat(pdate) - dt.timedelta(days=1)).isoformat()
    except Exception:
        return None
    days = (pdate,) if pdate >= _NHL_ET_DATED_FROM else (pdate, prev)
    for day in days:
        rows = [g for g in (prec.get("games") or []) if str(g.get("date") or "")[:10] == day]
        if len(rows) == 1:
            return rows[0]
        if rows:
            return None                 # two rows on one date: never guess
    return None


def _utc_stamp_et_day(stamp: Any) -> str:
    """A recorded_at stamp (naive = the runner's UTC clock) -> its US/Eastern date, EDT/EST-aware ('' when
    unparseable). (2026-12-26 audit: was a fixed 5-hour offset, an hour off all summer.)"""
    try:
        t = dt.datetime.fromisoformat(str(stamp or "")[:19])
    except Exception:
        return ""
    t = t.replace(tzinfo=dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return t.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    except Exception:
        return (t - dt.timedelta(hours=5)).date().isoformat()


def _rows_not_before_pick(prec: Optional[Dict[str, Any]], pick: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """(2026-12-26 audit) The player's box rows minus any game that was already over before the pick was
    written. An NHL prop dated 12/22 (recorded 12/22 8 AM ET) was settled at 8 PM ET that night, before its
    game had a box row, off the nearest row inside +/-2 days: the 12/20 game (Jeannot hits, Clarke blocks,
    both graded the wrong way; 273 NHL props since 11/1 were graded off a row two days before their date).
    A row dated before the pick's date AND before the (ET) day it was recorded is dropped, so the prop waits
    for its own game. Rows on or after the pick date, and UTC-shear rows a day early for a pick recorded
    before that game, are kept. No recorded_at -> rows unchanged."""
    if not prec:
        return prec
    rec_et = _utc_stamp_et_day(pick.get("recorded_at"))
    if not rec_et:
        return prec
    pdate = str(pick.get("date") or "")[:10]
    keep = [g for g in (prec.get("games") or [])
            if not (str(g.get("date") or "")[:10] < pdate and str(g.get("date") or "")[:10] < rec_et)]
    return dict(prec, games=keep)


def _grade_nhl_pick(pick: Dict[str, Any], by_name: Dict[str, Any],
                    games: List[Dict[str, Any]]) -> Optional[str]:
    """Skater hits/blocks props + puck line vs real box scores. Period-3 totals
    have no reliable ESPN period feed -> left unsettled rather than mis-graded."""
    market = (pick.get("market") or "").upper()
    source = (pick.get("source") or "").lower()
    subj = (pick.get("player_or_matchup") or "").strip()
    pdate = pick.get("date") or ""

    # Period totals (P3_OVER_1.5): graded from the box header's period scores.
    # Until 2026-10-22 these were written off as "no period feed" -- the feed
    # existed; espn_box_logs read the wrong key ("value" vs "displayValue") and
    # stored [None, None, None]. Regulation periods only (OT is index 3+).
    mp = re.match(r"P(\d)G?_(OVER|UNDER)_(\d+(?:\.\d+)?)", market)
    if mp or "p3" in source or "period" in source:
        if not mp:
            return None
        per, pside, pline = int(mp.group(1)), mp.group(2).lower(), float(mp.group(3))
        g = _find_nhl_game(subj, pdate, games)
        if not g:
            return None
        hp, ap = g.get("home_periods") or [], g.get("away_periods") or []
        if len(hp) < per or len(ap) < per or hp[per - 1] is None or ap[per - 1] is None:
            return None     # still no period data -> never guess
        tot = hp[per - 1] + ap[per - 1]
        if tot == pline:
            return "push"
        won = (tot > pline) if pside == "over" else (tot < pline)
        pick["outcome"] = {"period": per, "period_goals": tot, "line": pline, "side": pside.upper(),
                           "verify": f"{g.get('away_abbrev')} @ {g.get('home_abbrev')}: period {per} goals = {tot} (line {pline}, bet {pside}) on {g.get('date')}"}
        return "won" if won else "lost"

    # Moneyline (2026-10-28, game_lines_desk): ML_HOME / ML_AWAY. An NHL
    # moneyline includes overtime and the shootout -- the final score decides.
    if market in ("ML_HOME", "ML_AWAY"):
        g = _find_nhl_game(subj, pdate, games)
        if not g or g.get("home_score") is None or g.get("away_score") is None:
            return None
        hs, as_ = g["home_score"], g["away_score"]
        if hs == as_:
            return None     # not a final
        won = (hs > as_) if market == "ML_HOME" else (as_ > hs)
        pick["outcome"] = {"final_score": f"{g.get('away_abbrev')} {as_} @ {g.get('home_abbrev')} {hs}",
                           "market": market,
                           "verify": f"{g.get('away_abbrev')} {as_} @ {g.get('home_abbrev')} {hs}: {market}"}
        return "won" if won else "lost"

    # Puck line (game spread): {AWAY,HOME}_{PLUS,MINUS}_X / _pl_ source.
    # MINUS (the favourite giving 1.5) was never matched -- every favourite puck
    # line voided (found 2026-10-22). Covering -1.5 = winning by 2+.
    m = re.search(r"(AWAY|HOME)_(PLUS|MINUS)_(\d+(?:\.\d+)?)", market)
    if m or "_pl_" in source:
        g = _find_nhl_game(subj, pdate, games)
        if not g or g.get("home_score") is None:
            return None
        side = "home" if (m and m.group(1) == "HOME") or "home" in source else "away"
        line = float(m.group(3)) if m else 1.5
        minus = bool(m and m.group(2) == "MINUS")
        diff = (g["home_score"] - g["away_score"]) if side == "home" else (g["away_score"] - g["home_score"])
        won = (diff > line) if minus else (diff > -line)
        pick["outcome"] = {"final_score": f"{g.get('away_abbrev')} {g['away_score']} @ {g.get('home_abbrev')} {g['home_score']}",
                           "side": side, "line": line, "market": pick.get("market"),
                           "verify": f"{g.get('away_abbrev')} {g['away_score']} @ {g.get('home_abbrev')} {g['home_score']}: {side} {'+' if line>=0 else ''}{line} — {pick.get('market')}"}
        return "won" if won else "lost"

    # Anytime goal YES / NO -- a binary on the skater's goals, no number in the
    # market (so the over/under parser below skipped it and it always voided).
    ag = re.search(r"ANYTIME_GOAL_(YES|NO)", market) or re.search(r"anytime_goal_(yes|no)", source)
    if ag:
        prec = _rows_not_before_pick(by_name.get(_norm_name(subj)), pick)
        row = _pick_day_row(prec, pick)
        if row is None or row.get("goals") is None:
            return None
        scored = row["goals"] >= 1
        want_yes = ag.group(1).upper() == "YES"
        pick["outcome"] = {"stat": "goals", "actual": row["goals"], "side": ag.group(1).upper(),
                           "verify": f"{subj} — goals = {row['goals']} (anytime goal {ag.group(1).lower()}) on {row.get('date')}"}
        return "won" if scored == want_yes else "lost"

    # Skater prop (hits / blocks / shots / points / goals / assists).
    stat = _nhl_stat(source, market)
    mnum = re.search(r"(?:over|under)_(\d+(?:\.\d+)?)", (source + " " + market).lower())
    if stat is None or not mnum:
        return None
    line = float(mnum.group(1))
    side = "under" if "under" in (source + market).lower() else "over"
    prec = _rows_not_before_pick(by_name.get(_norm_name(subj)), pick)
    if not prec:
        return None
    # The pick date's own game only (2026-12-26 audit; was the nearest row within +/-2 days, which could
    # read a back-to-back's other night or, for a player who sat, a LATER game).
    game = _pick_day_row(prec, pick)
    for game in ([game] if game else []):
        val = game.get(stat)
        if val is None:
            continue
        over_wins = val > line
        won = (not over_wins) if side == "under" else over_wins
        pick["outcome"] = {"stat": stat, "actual": val, "line": line, "side": side.upper(),
                           "verify": f"{subj} — {stat} = {val} (line {line}, bet {side}) on {game.get('date')}"}
        return "won" if won else "lost"
    return None


def _et_today_str() -> str:
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    except Exception:
        return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=5)).date().isoformat()


def _price_bucket(american) -> Optional[str]:
    """heavy_fav: -200 or shorter; fav: -199 to -101; dog: -100 (even) to +199; longshot: +200 or longer.
    (2026-11-23) longshots split out of 'dog': NFL desk picks at +200 or longer went 0-4 with flat CLV while
    shorter prices beat the close, the classic sign of a model overstating long underdogs."""
    try:
        a = float(american)
    except (TypeError, ValueError):
        return None
    if a <= -200:
        return "heavy_fav"
    if a < -100:
        return "fav"
    if a >= 200:
        return "longshot"
    return "dog"


# (2026-12-15, Brandon: "Merge, leans info only") grade C leans are shown, not bet: not logged,
# not counted in any bet record, unit total or weekly scorecard. A desk pick (A, B) is unchanged.
LEANS_ARE_BETS = False


def _bet_grades() -> tuple:
    """The Board grades that are bets (read at call time, so the switch is one line)."""
    return ("A", "B", "C") if LEANS_ARE_BETS else ("A", "B")

def _news_pending(sport, game_date, commence=None, now=None) -> bool:
    """play_of_day.news_pending, imported late (play_of_day is a page builder, not a ledger dependency)."""
    import play_of_day as _pod
    return _pod.news_pending(sport, game_date, commence, now)


CLOSE_STALE_MIN = 60     # a close snapshot older than this before the start is not counted as the closing line


def _board_block(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Results of The Board: every graded bet (A/B/C) logged from board.json, at
    the DraftKings price it was logged at. A row is a board bet if its source is
    board_pick / board_alpha or the add-guard stamped one of them in
    also_sources. Grade comes from what the row IS, not from a stored label
    (labels are lost when a bet folds onto an existing row): a lean is a C; a
    desk pick is an A under a proven desk and a B otherwise."""
    def tags(p: Dict[str, Any]) -> set:
        return {p.get("source")} | set(p.get("also_sources") or ())

    def grade(p: Dict[str, Any], alpha: bool = False) -> str:
        if alpha and p.get("alpha_grade") in ("A", "B", "C"):
            return p["alpha_grade"]                      # what the locked Alpha list published
        if p.get("board_grade") in ("A", "B", "C"):
            return p["board_grade"]
        if p.get("source") in ("sport_lean", "board_pick", "board_alpha"):
            return "C"
        return "A" if str(p.get("desk_verdict") or "").lower() == "proven" else "B"

    rows = [p for p in history if not p.get("voided") and (tags(p) & {"board_pick", "board_alpha"})]

    def price(p: Dict[str, Any], alpha: bool = False):
        """The price the board showed: the locked Alpha price for the Alpha line, else the
        board's game-day price; the row's own logged price only when neither was stamped."""
        if alpha and p.get("alpha_price") is not None:
            return p["alpha_price"]
        return p.get("board_price") if p.get("board_price") is not None else p.get("book_american")

    def pay(p: Dict[str, Any], alpha: bool = False) -> float:
        if p.get("result") == "lost":
            return -1.0
        if p.get("result") != "won":
            return 0.0
        d = _american_to_decimal(price(p, alpha))
        return round(d - 1, 4) if d else float(p.get("payout_units") or 0)

    # CLOSING LINE VALUE (2026-11-13, "think like a sharp"): W-L over a few dozen bets is
    # mostly luck; whether we got a better number than the market's final pre-game price
    # converges far faster. Close = the last DraftKings snapshot taken before the start
    # (dk_lines_<sport>.json; the heartbeat is lossy, so it can be an hour or more early).
    # Counted only once the game has started, so a "close" is never a mid-day line.
    _now = dt.datetime.now(dt.timezone.utc)
    _lines: Dict[str, Dict[str, Any]] = {}
    for _sp in ("nfl", "nba", "nhl"):
        _lines[_sp.upper()] = (_load(os.path.join(DATA_DIR, f"dk_lines_{_sp}.json")).get("events") or {})

    def clv(p: Dict[str, Any], alpha: bool = False) -> Optional[Dict[str, Any]]:
        ev = (_lines.get(str(p.get("sport") or "").upper()) or {}).get(str(p.get("event_id") or "")) or {}
        c = ev.get("close") or {}
        try:
            started = dt.datetime.fromisoformat(str(ev.get("commence")).replace("Z", "+00:00")) <= _now
        except Exception:
            started = False
        side = "home" if str(p.get("market") or "").upper().endswith("HOME") else "away"
        cp = c.get("ml_home") if side == "home" else c.get("ml_away")
        d_ours, d_close = _american_to_decimal(price(p, alpha)), _american_to_decimal(cp)
        hp, ap = _american_to_decimal(c.get("ml_home")), _american_to_decimal(c.get("ml_away"))
        if not (started and d_ours and d_close and hp and ap):
            return None
        fair_home = (1 / hp) / (1 / hp + 1 / ap)
        pf = fair_home if side == "home" else 1 - fair_home
        try:      # how long before the start our "close" snapshot was taken (the heartbeat is lossy)
            mins = (dt.datetime.fromisoformat(str(ev.get("commence")).replace("Z", "+00:00"))
                    - dt.datetime.fromisoformat(str(c.get("at"))).replace(tzinfo=dt.timezone.utc)).total_seconds() / 60
        except Exception:
            mins = None
        return {"close_price": cp, "clv_pts": round((1 / d_close - 1 / d_ours) * 100, 2),     # + = we beat the close
                "clv_ev": round(pf * d_ours - 1, 4),                                             # EV of our price at the no-vig close
                "close_min_before": round(mins) if mins is not None else None,
                # (2026-11-23 audit) a "close" snapshot taken more than CLOSE_STALE_MIN before the start is not a
                # closing line: with GitHub's scheduler skipping runs, 12 of 33 closes 11/17-11/22 were taken
                # 1-5 hours early. Kept on the row, flagged, and left out of the CLV averages.
                "stale": mins is not None and mins > CLOSE_STALE_MIN}

    def line(ps: List[Dict[str, Any]], alpha: bool = False) -> Dict[str, Any]:
        done = [p for p in ps if p.get("settled") and p.get("result") in ("won", "lost", "push")]
        w = sum(1 for p in done if p["result"] == "won")
        l = sum(1 for p in done if p["result"] == "lost")
        net = round(sum(pay(p, alpha) for p in done), 3)
        cl_all = [x for x in (clv(p, alpha) for p in ps) if x]
        cl = [x for x in cl_all if not x.get("stale")]
        return {"n_settled": len(done), "wins": w, "losses": l, "net_units": net,
                "roi_pct": round(net / (w + l) * 100, 2) if (w + l) else None,
                "n_pending": sum(1 for p in ps if not p.get("settled")),
                "n_clv": len(cl),
                "n_clv_early_close": len(cl_all) - len(cl),
                "avg_clv_pts": round(sum(x["clv_pts"] for x in cl) / len(cl), 2) if cl else None,
                "beat_close_pct": round(sum(1 for x in cl if x["clv_pts"] > 0) / len(cl) * 100, 1) if cl else None,
                # (2026-12-15) beat_close_pct counts a close at our exact price as a miss: 28% of board bets
                # closed unchanged, so 32% "beat" read worse than it was. Better / same / worse, and the share
                # of the bets whose price moved that moved our way.
                "n_clv_better": sum(1 for x in cl if x["clv_pts"] > 0),
                "n_clv_same": sum(1 for x in cl if x["clv_pts"] == 0),
                "n_clv_worse": sum(1 for x in cl if x["clv_pts"] < 0),
                "beat_when_moved_pct": (round(sum(1 for x in cl if x["clv_pts"] > 0)
                                              / sum(1 for x in cl if x["clv_pts"] != 0) * 100, 1)
                                        if any(x["clv_pts"] != 0 for x in cl) else None),
                "avg_clv_ev_pct": round(sum(x["clv_ev"] for x in cl) / len(cl) * 100, 2) if cl else None,
                "median_close_min_before": (sorted(x["close_min_before"] for x in cl if x.get("close_min_before") is not None)
                                            or [None])[len([x for x in cl if x.get("close_min_before") is not None]) // 2]}

    def team(p: Dict[str, Any]) -> str:
        parts = [x.strip() for x in str(p.get("player_or_matchup") or "").split("@", 1)]
        if len(parts) != 2:
            return ""
        return parts[1] if str(p.get("market") or "").upper().endswith("HOME") else parts[0]

    def _row(p):
        # (2026-12-15) an Alpha entry published as a C lean is not an Alpha bet: show the row as the desk pick it is
        al = "board_alpha" in tags(p) and grade(p, True) in _bet_grades()
        return {"date": str(p.get("date") or "")[:10], "sport": p.get("sport"), "grade": grade(p, al),
                "is_alpha": al, "matchup": p.get("player_or_matchup"), "team": team(p),
                "market": p.get("market"), "book_american": price(p, al),
                "result": p.get("result") if p.get("settled") else "pending",
                "payout_units": pay(p, al) if p.get("settled") else None,
                "close_price": (clv(p, al) or {}).get("close_price"),
                "clv_pts": (clv(p, al) or {}).get("clv_pts"),
                "close_early": bool((clv(p, al) or {}).get("stale")),
                "close_min_before": (clv(p, al) or {}).get("close_min_before"),
                "final": (p.get("outcome") or {}).get("final_score")}

    # (2026-12-15) leans are info only: every bet line counts A and B only, and the Alpha line counts what the
    # locked list published as A or B. Leans logged before the switch keep their own line, by_grade["C"],
    # marked info_only, and are never summed into a bet total.
    BET_GRADES = _bet_grades()
    leans = [p for p in rows if grade(p) not in BET_GRADES]
    rows = [p for p in rows if grade(p) in BET_GRADES]
    alpha = [p for p in rows if "board_alpha" in tags(p) and grade(p, True) in BET_GRADES]
    recent = sorted(rows, key=lambda p: (str(p.get("date") or ""), "board_alpha" in tags(p), str(p.get("sport") or "")),
                    reverse=True)[:60]
    days: Dict[str, Dict[str, Any]] = {}
    for p in rows:
        d = str(p.get("date") or "")[:10]
        days.setdefault(d, []).append(p)
    return {
        "all_bets": line(rows),
        "alpha": line(alpha, alpha=True),
        "by_grade": dict({g: line([p for p in rows if grade(p) == g]) for g in BET_GRADES},
                         **({} if "C" in BET_GRADES else {"C": dict(line(leans), info_only=True)})),
        "leans_are_bets": LEANS_ARE_BETS,
        # (2026-11-13) by the price we took: is the record carried by heavy chalk?
        "by_price": {k: line([p for p in rows if _price_bucket(price(p)) == k]) for k in ("heavy_fav", "fav", "dog", "longshot")},
        "by_sport": {sp: line([p for p in rows if str(p.get("sport") or "").upper() == sp])
                     for sp in sorted({str(p.get("sport") or "").upper() for p in rows})},
        # (2026-11-16 review) today and earlier only: desk picks on future dates took 8 of the 14 slots
        "by_day": {d: dict(line(ps), alpha=line([p for p in ps if "board_alpha" in tags(p)
                                                 and grade(p, True) in BET_GRADES], alpha=True))
                   for d, ps in sorted(((d, ps) for d, ps in days.items() if d <= _et_today_str()), reverse=True)[:14]},
        "first_date": min((str(p.get("date"))[:10] for p in rows), default=None),
        "recent": [_row(p) for p in recent],
        # (2026-11-16 audit) EVERY unsettled board bet, uncapped: a logged bet whose price later moved past
        # the bar leaves the board's live picks but stays open in the record, and must stay visible
        "open": [_row(p) for p in sorted((p for p in rows if not p.get("settled")),
                                         key=lambda p: (str(p.get("date") or ""), str(p.get("sport") or "")))],
        "definition": ("Every bet on The Board (grades A and B, the desk picks), graded on the final score at the "
                       "DraftKings price the board showed when its edge first appeared; an Alpha pick at its locked "
                       "price. Alpha = the day's locked top-scored bets. Grade C model leans are shown for "
                       "information only since Dec 15, 2026: not an edge, not a bet, and not in any total here. "
                       "Leans logged before then are listed on their own line. None of this is part of the curated "
                       "record."),
    }


def _sport_plays_block(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Every per-sport play that was logged, lean or desk pick, with its result.
    A desk pick is the desk's own ledger row carrying also_sources=sport_play
    (or a standalone sport_play row); a lean is a sport_lean row."""
    def kind(p: Dict[str, Any]) -> Optional[str]:
        if p.get("source") == "sport_lean":
            return "lean"
        if p.get("source") == "sport_play" or "sport_play" in (p.get("also_sources") or ()):
            return "desk pick"
        return None

    rows = [(kind(p), p) for p in history if not p.get("voided")]
    rows = [(k, p) for k, p in rows if k]

    def line(ps: List[Dict[str, Any]]) -> Dict[str, Any]:
        done = [p for p in ps if p.get("settled") and p.get("result") in ("won", "lost", "push")]
        w = sum(1 for p in done if p["result"] == "won")
        l = sum(1 for p in done if p["result"] == "lost")
        net = round(sum((p.get("payout_units") or 0) for p in done), 3)
        return {"n_settled": len(done), "wins": w, "losses": l, "net_units": net,
                "roi_pct": round(net / (w + l) * 100, 2) if (w + l) else None,
                "n_pending": sum(1 for p in ps if not p.get("settled"))}

    def team(p: Dict[str, Any]) -> str:
        parts = [x.strip() for x in str(p.get("player_or_matchup") or "").split("@", 1)]
        if len(parts) != 2:
            return ""
        return parts[1] if str(p.get("market") or "").upper().endswith("HOME") else parts[0]

    recent = sorted(rows, key=lambda kp: (str(kp[1].get("date") or ""), str(kp[1].get("sport") or "")), reverse=True)[:16]
    return {
        "leans": line([p for k, p in rows if k == "lean"]),
        "desk_picks": line([p for k, p in rows if k == "desk pick"]),
        "first_date": min((str(p.get("date"))[:10] for _, p in rows), default=None),
        "recent": [{"date": str(p.get("date") or "")[:10], "sport": p.get("sport"), "kind": k,
                    "matchup": p.get("player_or_matchup"), "team": team(p), "market": p.get("market"),
                    "book_american": p.get("book_american"),
                    "result": p.get("result") if p.get("settled") else "pending",
                    "payout_units": p.get("payout_units") if p.get("settled") else None,
                    "final": (p.get("outcome") or {}).get("final_score")} for k, p in recent],
        "definition": ("The play shown for each major sport on each day, graded at the DraftKings price it was "
                       "logged at. 'desk pick' = a pick with an edge under the desk's rule; 'lean' = the favourite "
                       "the model and DraftKings both favour on a day the desk has no pick (not an edge). The two "
                       "are counted separately and are never summed."),
    }


def _sport_leans_block(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Forward record of the per-sport model leans (source "sport_lean")."""
    rows = [p for p in history if p.get("source") == "sport_lean" and not p.get("voided")]
    done = [p for p in rows if p.get("settled") and p.get("result") in ("won", "lost", "push")]

    def line(ps: List[Dict[str, Any]]) -> Dict[str, Any]:
        w = sum(1 for p in ps if p["result"] == "won")
        l = sum(1 for p in ps if p["result"] == "lost")
        net = round(sum((p.get("payout_units") or 0) for p in ps), 3)
        return {"n_settled": len(ps), "wins": w, "losses": l, "net_units": net,
                "roi_pct": round(net / (w + l) * 100, 2) if (w + l) else None}

    def team(p: Dict[str, Any]) -> str:
        parts = [x.strip() for x in str(p.get("player_or_matchup") or "").split("@", 1)]
        if len(parts) != 2:
            return ""
        return parts[1] if str(p.get("market") or "").upper().endswith("HOME") else parts[0]

    by_sport = {}
    for sp in sorted({str(p.get("sport") or "").upper() for p in rows}):
        by_sport[sp] = dict(line([p for p in done if str(p.get("sport") or "").upper() == sp]),
                            n_pending=sum(1 for p in rows if str(p.get("sport") or "").upper() == sp and not p.get("settled")))
    recent = sorted(rows, key=lambda p: (str(p.get("date") or ""), str(p.get("sport") or "")), reverse=True)[:12]
    return dict(
        line(done),
        n_pending=sum(1 for p in rows if not p.get("settled")),
        first_date=min((str(p.get("date"))[:10] for p in rows), default=None),
        last_date=max((str(p.get("date"))[:10] for p in rows), default=None),
        by_sport=by_sport,
        recent=[{"date": str(p.get("date") or "")[:10], "sport": p.get("sport"), "matchup": p.get("player_or_matchup"),
                 "team": team(p), "market": p.get("market"), "book_american": p.get("book_american"),
                 "result": p.get("result") if p.get("settled") else "pending",
                 "payout_units": p.get("payout_units") if p.get("settled") else None,
                 "final": (p.get("outcome") or {}).get("final_score")} for p in recent],
        definition=("Model leans: the per-sport play on a day a desk has no pick with an edge -- the favourite its "
                    "model and DraftKings both favour. Logged at the DraftKings price, graded on the final score. "
                    "Not an edge (expected value is the book's margin) and never part of the curated record."),
    )


def _settle_picks(history: List[Dict[str, Any]]) -> int:
    """Try to settle each unsettled pick. Returns count newly settled."""
    n_settled = 0
    # Index outcomes by sport+matchup+date
    historical_mlb = _load(os.path.join(DATA_DIR, "historical_mlb.json")).get("games") or []
    gamelogs = _load(os.path.join(DATA_DIR, "player_gamelogs.json"))
    bpid = gamelogs.get("by_player_id") or {}
    # Index gamelogs by lowercased player name
    by_name = {}
    for pid, prec in bpid.items():
        if isinstance(prec, dict):
            by_name[_norm_name(prec.get("name"))] = prec
    # Non-MLB real outcomes (box scores + finals) so each sport's picks settle +
    # feed the learning loop instead of voiding. WNBA is live now; NBA + NFL are
    # wired ahead of their seasons (gamelog files appear when those sports run).
    wnba_by_name = {_norm_name(k): v for k, v in (_load(os.path.join(DATA_DIR, "wnba_player_gamelogs.json")).get("by_name") or {}).items()}
    wnba_games = _load(os.path.join(DATA_DIR, "wnba_historical.json")).get("games") or []
    nba_by_name = {_norm_name(k): v for k, v in (_load(os.path.join(DATA_DIR, "nba_player_gamelogs.json")).get("by_name") or {}).items()}
    nba_games = _load(os.path.join(DATA_DIR, "nba_historical.json")).get("games") or []
    nfl_by_name = {_norm_name(k): v for k, v in (_load(os.path.join(DATA_DIR, "nfl_player_gamelogs.json")).get("by_name") or {}).items()}
    nfl_games = _load(os.path.join(DATA_DIR, "nfl_historical.json")).get("games") or []
    # historical_nfl.json (historical_games.py) carries the ESPN event id; the
    # box-log finals only do from 2026-11-03. Ids first, so grading by id works.
    nfl_games = (_load(os.path.join(DATA_DIR, "historical_nfl.json")).get("games") or []) + nfl_games
    ncaaf_games = _load(os.path.join(DATA_DIR, "historical_ncaaf.json")).get("games") or []
    nhl_by_name = {_norm_name(k): v for k, v in (_load(os.path.join(DATA_DIR, "nhl_player_gamelogs.json")).get("by_name") or {}).items()}
    nhl_games = _load(os.path.join(DATA_DIR, "nhl_historical.json")).get("games") or []
    # Individual / match sports (golf finish, tennis match result, UFC fight result)
    # so those picks settle on simple outcomes instead of voiding.
    golf_tournaments = _load(os.path.join(DATA_DIR, "golf_results.json")).get("tournaments") or []
    tennis_matches = _load(os.path.join(DATA_DIR, "tennis_results.json")).get("matches") or []
    ufc_fights = _load(os.path.join(DATA_DIR, "ufc_results.json")).get("fights") or []
    f1_events = _load(os.path.join(DATA_DIR, "f1_results.json")).get("events") or []
    soccer_matches = _load(os.path.join(DATA_DIR, "soccer_results.json")).get("matches") or []

    for p in history:
        if p.get("settled"): continue
        # 12-hour cool-off so we don't settle against same-name prior-day game
        try:
            rec_at = dt.datetime.fromisoformat(p.get("recorded_at") or "")
            fresh = (dt.datetime.now() - rec_at).total_seconds() < 12 * 3600
        except Exception:
            continue
        if fresh:
            # (2026-11-14) A moneyline carrying an ESPN event id that is in this sport's finals
            # settles at once: the id rules out the prior-day same-name game the cool-off guards
            # against. (MEM -162, logged 3:33 PM ET when it joined the Alpha, sat final but
            # 'pending' until 3:33 AM.) Everything else keeps the cool-off.
            gl = {"NBA": nba_games, "WNBA": wnba_games, "NHL": nhl_games, "NFL": nfl_games}.get(str(p.get("sport") or "").upper())
            r_id = _grade_ml_by_event_id(p, gl) if gl is not None else None
            if r_id is None:
                continue
            dec = _american_to_decimal(_price_american(p))
            if dec is None:            # same rule as below: no price on record -> void, never paid
                p["voided"] = True
                p["voided_at"] = dt.datetime.now().isoformat(timespec="seconds")
                p["voided_reason"] = (f"unpriced: no price on record at settlement (graded {r_id}; "
                                      "outcome kept, no payout -- never a placeholder -110)")
                p.setdefault("outcome", {})["graded_result_unpaid"] = r_id
                continue
            p["settled"] = True
            p["result"] = r_id
            p["settled_at"] = dt.datetime.now().isoformat(timespec="seconds")
            p["settled_by"] = "event_id"
            p["payout_units"] = round(dec - 1, 4) if r_id == "won" else (0.0 if r_id == "push" else -1.0)
            n_settled += 1
            continue

        market = (p.get("market") or "").lower()
        result = None
        # FAIL CLOSED (2026-11-03): no price on record -> no payout. This used
        # to fall back to decimal 1.91 (-110) and paid a placeholder.
        decimal_odds = _american_to_decimal(_price_american(p))

        sport = (p.get("sport") or "").upper()
        if sport == "WNBA":
            result = _grade_wnba_pick(p, wnba_by_name, wnba_games)
        elif sport == "NBA":
            result = _grade_wnba_pick(p, nba_by_name, nba_games)   # same basketball grader
        elif sport == "NFL":
            result = _grade_nfl_pick(p, nfl_by_name, nfl_games)
        elif sport in ("NCAAF", "CFB"):
            # Without this branch an NCAAF pick fell through to the MLB default
            # and tried to settle against baseball finals -- it could never
            # grade and would age into an unsettleable void (the exact silent
            # rot that hid 'HOME ML' for a full season).
            result = _grade_cfb_pick(p, ncaaf_games)
        elif sport == "NHL":
            result = _grade_nhl_pick(p, nhl_by_name, nhl_games)
        elif sport == "GOLF":
            result = _grade_golf_pick(p, golf_tournaments)
        elif sport == "TENNIS":
            result = _grade_tennis_pick(p, tennis_matches)
        elif sport == "UFC":
            result = _grade_ufc_pick(p, ufc_fights)
        elif sport == "F1":
            result = _grade_f1_pick(p, f1_events)
        elif sport in ("EPL", "MLS", "UCL", "UEL", "SOCCER", "LALIGA", "SERIEA",
                       "BUNDESLIGA", "LIGUE1", "WORLDCUP", "FIFA.WORLD"):
            result = _grade_soccer_pick(p, soccer_matches)
        else:
            # MLB / default (unchanged). Game-level: FULL-GAME moneyline or FULL-GAME
            # total ONLY. Props like team_sb_under_0.5 / inning totals contain
            # "under_"/"over_" but are NOT full-game totals; a true game total is
            # exactly "over_X"/"under_X" with nothing else.
            # 'HOME ML'/'AWAY ML' (rlm_strong, found 2026-09-02 with 75 stuck
            # pendings and ZERO ever settled) normalizes to ml_home/ml_away here
            # so the branch below grades it like any other moneyline vocab.
            if market in ("home ml", "home_ml"):
                market = "ml_home"
            elif market in ("away ml", "away_ml"):
                market = "ml_away"
            is_game_line = (("ml_home" in market) or ("ml_away" in market)
                            or re.fullmatch(r"[a-z]{2,4}_ml", market) is not None
                            or re.fullmatch(r"(over|under)_\d+(?:\.\d+)?", market) is not None
                            # Run lines (2026-10-22): HOME/AWAY_MINUS/PLUS_1.5 from
                            # mlb_run_line_props had NO branch -- 0 ever settled,
                            # every one aged into an 'unsettleable' void.
                            or re.fullmatch(r"(home|away)_(plus|minus)_\d+(?:\.\d+)?", market) is not None)
            if is_game_line:
                matchup = (p.get("player_or_matchup") or "").lower()
                for g in historical_mlb:
                    g_date = (g.get("date") or "")[:10]
                    if g_date != p.get("date"): continue
                    # ESPN->model abbrev bridge: see _mlb_same_game (rewrites
                    # 2026-08-17; away-side prefix codes 2026-10-26).
                    if not _mlb_same_game(matchup, g): continue
                    if g.get("home_score") is None: continue
                    home_s = g.get("home_score") or 0
                    away_s = g.get("away_score") or 0
                    total = home_s + away_s
                    if "over_" in market or "under_" in market:
                        try:
                            line = float(market.split("_")[-1])
                        except Exception:
                            break
                        is_over = "over_" in market
                        if total == line: result = "push"
                        elif (is_over and total > line) or (not is_over and total < line): result = "won"
                        else: result = "lost"
                    elif re.fullmatch(r"(home|away)_(plus|minus)_\d+(?:\.\d+)?", market):
                        _side, _sign, _ln = market.split("_", 2)
                        _ln = float(_ln)
                        _diff = (home_s - away_s) if _side == "home" else (away_s - home_s)
                        _need = _ln if _sign == "minus" else -_ln
                        result = "push" if _diff == _need else ("won" if _diff > _need else "lost")
                    elif "ml_home" in market:
                        result = "won" if home_s > away_s else "lost"
                    elif "ml_away" in market:
                        result = "won" if away_s > home_s else "lost"
                    elif re.fullmatch(r"[a-z]{2,4}_ml", market):
                        # '{TEAM}_ML' vocab (e.g. WSN_ML): resolve which side the
                        # named team is, then grade that side. PREFIX-TOLERANT
                        # (2026-09-02): exact == could never match the prefix
                        # vocab pairs (SFG/SF, KCR/KC, TBR/TB, SDP/SD) -- the
                        # matchup substring tolerated them but this compare
                        # didn't, so e.g. SFG_ML sat pending forever.
                        _ab = lambda s: {"wsh": "wsn", "az": "ari", "ath": "oak"}.get(
                            (s or "").lower(), (s or "").lower())
                        _team = _ab(market[:-3])
                        _aw, _hm = _ab(g.get("away_abbrev")), _ab(g.get("home_abbrev"))
                        _same = lambda a, b: bool(a and b) and (a == b or a.startswith(b) or b.startswith(a))
                        if _same(_team, _aw) and not _same(_team, _hm):
                            result = "won" if away_s > home_s else "lost"
                        elif _same(_team, _hm) and not _same(_team, _aw):
                            result = "won" if home_s > away_s else "lost"
                        else:
                            break   # named team isn't (unambiguously) in the matched game
                    # Record the real final score that settled it (verifiable).
                    away_ab = g.get("away_abbrev", ""); home_ab = g.get("home_abbrev", "")
                    p["outcome"] = {
                        "final_score": f"{away_ab} {away_s} @ {home_ab} {home_s}",
                        "total_runs": total,
                        "verify": (f"{away_ab} @ {home_ab}: final {away_s}-{home_s} "
                                   f"(total {total} runs) on {p.get('date')}"),
                    }
                    break
            else:
                result = _grade_batter_prop(market, p, by_name)

        if result and result in ("won", "lost") and decimal_odds is None:
            p["voided"] = True
            p["voided_at"] = dt.datetime.now().isoformat(timespec="seconds")
            p["voided_reason"] = (f"unpriced: no price on record at settlement (graded {result}; "
                                  "outcome kept, no payout -- never a placeholder -110)")
            p.setdefault("outcome", {})["graded_result_unpaid"] = result
            continue
        if result:
            p["settled"] = True
            p["result"] = result
            p["settled_at"] = dt.datetime.now().isoformat(timespec="seconds")
            if result == "won":
                p["payout_units"] = round(decimal_odds - 1, 4)
            elif result == "lost":
                p["payout_units"] = -1.0
            else:
                p["payout_units"] = 0.0
            n_settled += 1

    return n_settled


def _bootstrap_from_locks_history(history, existing_ids) -> int:
    """Import all settled locks from locks_history.json into our unified
    ledger so we don't lose yesterday's W/L data."""
    n_imported = 0
    locks_doc = _load(os.path.join(DATA_DIR, "locks_history.json"))
    for L in (locks_doc.get("history") or []):
        if not L.get("settled"): continue
        sport = L.get("sport")
        pm = L.get("player_or_matchup")
        market = L.get("market")
        date = L.get("date")
        if not all([sport, pm, market, date]): continue
        pid = _pick_id("lock_of_day", sport, pm, market, date)
        if pid in existing_ids: continue
        history.append({
            "pick_id": pid,
            "source": "lock_of_day",
            "sport": sport,
            "player_or_matchup": pm,
            "market": market,
            "prob": L.get("prob"),
            "edge_pct": L.get("edge_pct"),
            "fair_american": L.get("fair_american"),
            "date": date,
            "recorded_at": L.get("recorded_at"),
            "settled": True,
            "result": L.get("result"),
            "payout_units": L.get("payout_units"),
            "settled_at": L.get("settled_at"),
            "_bootstrapped_from": "locks_history",
        })
        existing_ids.add(pid)
        n_imported += 1
    return n_imported


VOID_AFTER_DAYS = 4


def _void_stale_pending(history: List[Dict[str, Any]]) -> int:
    """Mark long-pending picks that can never settle as VOID (not settled).

    A pick whose game date is more than VOID_AFTER_DAYS in the past and is still
    unsettled has no reachable outcome (other-sport picks with no box-score feed,
    or data-retention gaps). Carrying it as 'pending' forever is dishonest and
    makes the ledger un-self-cleaning. Voided picks are excluded from pending and
    are NOT counted in settled / W-L / ROI (the `voided` flag is separate from
    `settled`, so no settled-stat logic changes). MLB props settle within ~2 days
    via gamelogs, so a 4-day cutoff only catches the genuinely un-gradeable.
    """
    today = dt.date.today()
    n = 0
    for p in history:
        if p.get("settled") or p.get("voided"):
            continue
        try:
            gd = dt.date.fromisoformat((p.get("date") or "")[:10])
        except Exception:
            continue
        if (today - gd).days > VOID_AFTER_DAYS:
            p["voided"] = True
            p["voided_at"] = dt.datetime.now().isoformat(timespec="seconds")
            p["voided_reason"] = f"unsettleable: no outcome feed within {VOID_AFTER_DAYS} days"
            n += 1
    return n


# 2026 NFL Week 1 kickoff week. Preseason games before this date are not
# priceable by the season-baseline model (see nfl_player_props' preseason gate).
_NFL_2026_WEEK1 = "2026-09-08"


def _void_preseason_nfl(history: List[Dict[str, Any]]) -> int:
    """Void NFL model-prop picks taken on PRESEASON games (idempotent).

    95 preseason props entered the ledger before the generator's preseason gate
    shipped (2026-08-13) -- season-baseline projections priced starters as if
    they'd play four quarters (0.80 conviction at -400 on players who log six
    snaps). Grading those off real box scores would pour structural noise into
    the record and the nfl_* family calibration, so they are no-actioned. Runs
    BEFORE settlement so a preseason pick can never grade first;
    _reconcile_settled_voids treats 'preseason' voids as intentional.
    """
    n = 0
    for p in history:
        if p.get("voided"):
            continue
        if str(p.get("sport") or "").upper() != "NFL":
            continue
        if not str(p.get("source") or "").startswith("nfl_"):
            continue
        if (p.get("date") or "")[:10] >= _NFL_2026_WEEK1:
            continue
        p["voided"] = True
        p["voided_at"] = dt.datetime.now().isoformat(timespec="seconds")
        p["voided_reason"] = ("preseason: season-baseline projections don't price "
                              "coach-scripted preseason usage; NFL picks start Week 1")
        n += 1
    return n


def _void_preseason_nhl(history: List[Dict[str, Any]]) -> int:
    """Void NHL picks dated before the 2026-27 opener (idempotent).

    The NHL generators had no preseason gate: 9/16-9/28 they priced preseason
    games (split squads, AHL call-ups, goalies in rotation) off season-baseline
    rates -- the exact flaw that got 95 NFL preseason props retired in August.
    Applied to ALL of them regardless of result (71 had settled at -24.4u; 54
    more were outage-voided and would otherwise have been resurrected by the
    10/22 backfill), so the rule is the window, never the outcome. Picks dated
    9/27-9/28 may include games from the 9/29 opener (they were stamped with
    the snapshot day, see _nhl_intake) -- their game date can't be recovered,
    so they go too. _reconcile_settled_voids treats 'preseason' voids as
    intentional.
    """
    n = 0
    now = dt.datetime.now().isoformat(timespec="seconds")
    for p in history:
        if str(p.get("sport") or "").upper() != "NHL":
            continue
        d = str(p.get("date") or "")[:10]
        if not ("2026-09-01" <= d < _NHL_2026_OPENER):
            continue
        if str(p.get("voided_reason") or "").startswith(("preseason", "duplicate wager")):
            continue
        p["voided"] = True
        p["voided_at"] = now
        p["voided_reason"] = ("preseason: picks made before the 2026-09-29 NHL opener priced "
                              "preseason lineups off season-baseline rates")
        n += 1
    return n


def _void_preseason_mlb(history: List[Dict[str, Any]]) -> int:
    """Void MLB picks dated in a spring window (idempotent; 2026-12-15).

    Same rule as _void_preseason_nfl / _void_preseason_nhl, set up BEFORE the
    first spring EdgeStat has met: Feb 1 up to the day before that season's
    opener (mlb_season.MLB_OPENERS; 2027 opener 3/24, Spring Training from
    2/19). The schedule gate in data_fetcher stops the main slate, but other
    MLB generators read the schedule on their own; this net catches whatever
    they log. Applied regardless of result -- the rule is the window, never the
    outcome. _reconcile_settled_voids keeps 'preseason' voids.
    """
    from mlb_season import in_spring_window
    n = 0
    now = dt.datetime.now().isoformat(timespec="seconds")
    for p in history:
        if str(p.get("sport") or "").upper() != "MLB":
            continue
        d = str(p.get("game_date") or p.get("date") or "")[:10]
        if not in_spring_window(d):
            continue
        if str(p.get("voided_reason") or "").startswith(("preseason", "duplicate wager")):
            continue
        p["voided"] = True
        p["voided_at"] = now
        p["voided_reason"] = ("preseason: MLB spring training / exhibition window, priced off "
                              "season-baseline rates; MLB picks start on Opening Day")
        n += 1
    return n


def _reconcile_settled_voids(history: List[Dict[str, Any]]) -> int:
    """Clear a stale void from any pick that is now settled with a real outcome.

    A pick can be voided at the 4-day mark (no feed yet) and THEN settled in a
    later run once the feed arrives -- most often when a new sport's grader ships
    after its picks had already aged out (this happened in bulk for WNBA/NBA/golf
    when their adapters landed). Such a pick ends up flagged BOTH settled and
    voided, so it is double-counted (in W-L/ROI and in the void tally) and the
    by-sport record looks empty. The real outcome wins -- drop the void.
    """
    n = 0
    for p in history:
        if p.get("settled") and p.get("voided"):
            # A duplicate-wager void is INTENTIONAL on a settled pick (the same
            # event was counted more than once; the extra copies are voided by
            # _collapse_duplicate_wagers). Never resurrect those.
            if str(p.get("voided_reason") or "").startswith("duplicate wager"):
                continue
            # Preseason voids are intentional too -- a graded preseason prop must
            # never resurrect into the record (the game is structurally
            # unpriceable by the season-baseline model, win or lose).
            if str(p.get("voided_reason") or "").startswith("preseason"):
                continue
            # Unpriced moneylines (2026-10-23): graded at a placeholder price
            # with no real line on record -- no honest payout exists.
            if str(p.get("voided_reason") or "").startswith(("unpriced", "unposted")):
                continue
            # RLM date-conflation voids are intentional (2026-09-02): those rows
            # never named a real single game, so no later grade is trustworthy.
            if str(p.get("voided_reason") or "").startswith("rlm"):
                continue
            p["voided"] = False
            p.pop("voided_reason", None)
            p.pop("voided_at", None)
            n += 1
    return n


def _correct_misrouted_grades(history: List[Dict[str, Any]]) -> int:
    """One-time correction: un-settle + void picks mis-graded by the old
    over-broad game-level routing. Props that contain over_/under_ (team SB,
    inning totals, first-5 totals) were graded against the FULL-game run total
    and almost always recorded 'lost' -- fabricated losses. We have no feed to
    grade them correctly, so the honest result is void (removed from W/L/ROI).
    Idempotent: once voided they are skipped."""
    n = 0
    for p in history:
        if not p.get("settled") or p.get("voided"):
            continue
        # SCOPE GUARD (2026-06-10): this correction exists for the legacy MLB
        # game-line mis-route ONLY. It used to fire on ANY settled market
        # containing over_/under_ -- which is every basketball/hockey/soccer
        # prop -- so each newly-graded WNBA pick was un-settled and voided the
        # moment it settled (the silent killer behind WNBA's 0-settled, 250-void
        # ledger). A pick graded by its own sport's prop/total grader stamps a
        # verifiable outcome (stat/actual or team_total); only the wrong-path
        # game-line grade lacks one. Never touch those, and never touch non-MLB.
        if (p.get("sport") or "").upper() != "MLB":
            continue
        out = p.get("outcome") or {}
        if any(k in out for k in ("stat", "actual", "team_total")):
            continue
        m = (p.get("market") or "").lower()
        routed_gl = (any(k in m for k in ("ml_home", "ml_away", "over_", "under_"))
                     and "pp_" not in m)
        true_gl = (("ml_home" in m) or ("ml_away" in m)
                   or re.fullmatch(r"(over|under)_\d+(?:\.\d+)?", m) is not None)
        if routed_gl and not true_gl:
            p["settled"] = False
            p["result"] = "pending"
            p["payout_units"] = None
            p.pop("settled_at", None)
            p["voided"] = True
            p["voided_at"] = dt.datetime.now().isoformat(timespec="seconds")
            p["voided_reason"] = "mis-graded prop (was scored as a full-game total); voided"
            n += 1
    return n


def _mlb_same_game(matchup: str, g: Dict[str, Any]) -> bool:
    """True when a pick's 'AWY @ HOM' names the ESPN game g, side by side.

    The old test was a substring check on the whole string, which tolerates
    model-vs-ESPN code differences (TBR/TB, KCR/KC, SDP/SD, SFG/SF) only for
    the HOME team: 'cle @ tb' is inside 'cle @ tbr', but 'tb @ mil' is NOT
    inside 'tbr @ mil'. Every game line with one of those teams AWAY never
    graded and aged into an 'unsettleable' void (2026-10-26: 24 curated picks,
    plus the World Series games in Milwaukee). Each side is now compared
    prefix-tolerantly, after the rewrite aliases (WSH/WSN, AZ/ARI, ATH/OAK)."""
    mu = str(matchup or "").lower()
    if "@" not in mu:
        return False
    pa, ph = [x.strip() for x in mu.split("@", 1)]
    ab = lambda s: {"wsh": "wsn", "az": "ari", "ath": "oak"}.get(str(s or "").lower(), str(s or "").lower())
    same = lambda a, b: bool(a and b) and (a == b or a.startswith(b) or b.startswith(a))
    return same(pa, ab(g.get("away_abbrev"))) and same(ph, ab(g.get("home_abbrev")))


def _recompute_result(p: Dict[str, Any], historical_mlb, by_name) -> Optional[str]:
    """Re-grade a pick against the CURRENT box-score feeds. Returns
    'won'/'lost'/'push', or None when it can't be confidently graded. Side
    effect: sets/refreshes p['outcome'] with the verifiable detail so the record
    stays auditable. This is the single grading authority shared by the backfill
    and re-settlement passes, so the two never disagree."""
    market = (p.get("market") or "").lower()
    if market in ("home ml", "home_ml"): market = "ml_home"
    elif market in ("away ml", "away_ml"): market = "ml_away"
    is_game_line = (("ml_home" in market) or ("ml_away" in market)
                    or re.fullmatch(r"(over|under)_\d+(?:\.\d+)?", market) is not None)
    if is_game_line:
        matchup = (p.get("player_or_matchup") or "").lower()
        for g in historical_mlb:
            if (g.get("date") or "")[:10] != p.get("date"): continue
            if not _mlb_same_game(matchup, g): continue
            if g.get("home_score") is None: continue
            home_s = g.get("home_score") or 0; away_s = g.get("away_score") or 0
            total = home_s + away_s
            a_ab = g.get("away_abbrev", ""); h_ab = g.get("home_abbrev", "")
            p["outcome"] = {"final_score": f"{a_ab} {away_s} @ {h_ab} {home_s}",
                            "total_runs": total,
                            "verify": f"{a_ab} @ {h_ab}: final {away_s}-{home_s} (total {total}) on {p.get('date')}"}
            if "over_" in market or "under_" in market:
                try: ln = float(market.split("_")[-1])
                except Exception: return None
                return "push" if total == ln else ("won" if (("over_" in market) == (total > ln)) else "lost")
            if "ml_home" in market:
                return "won" if home_s > away_s else "lost"
            if "ml_away" in market:
                return "won" if away_s > home_s else "lost"
            return None
        return None
    return _grade_batter_prop(market, p, by_name)  # sets p["outcome"]


def _attach_outcomes(history: List[Dict[str, Any]]) -> int:
    """Backfill the verifiable box-score outcome onto already-settled picks that
    don't have one yet, so the EXISTING track record is auditable (not just new
    picks). Adds the 'outcome' detail + a provisional 'outcome.check'. It does
    NOT flip results -- the authoritative agree/re-settle pass is
    _resettle_on_revision (runs immediately after)."""
    historical_mlb = _load(os.path.join(DATA_DIR, "historical_mlb.json")).get("games") or []
    gamelogs = _load(os.path.join(DATA_DIR, "player_gamelogs.json")).get("by_player_id") or {}
    by_name = {_norm_name(prec.get("name")): prec
               for prec in gamelogs.values() if isinstance(prec, dict)}
    n = 0
    for p in history:
        if not p.get("settled") or p.get("outcome"):
            continue
        recomputed = _recompute_result(p, historical_mlb, by_name)
        if p.get("outcome"):
            n += 1
            rec = p.get("result")
            if recomputed and recomputed != rec:
                p["outcome"]["check"] = f"recorded {rec}; current box score -> {recomputed} (stat revised after settle)"
            else:
                p["outcome"]["check"] = "verified"
    return n


def _regrade_strict(p: Dict[str, Any], historical_mlb, by_name) -> Optional[str]:
    """Conservative re-grade used ONLY by the re-settle pass. Returns
    'won'/'lost'/'push' only when the CURRENT data gives a single unambiguous
    answer; returns None when ambiguous so we never flip a pick we can't pin to
    one game. The key guard is doubleheaders: a pick like 'CHW @ SF ML_AWAY' or
    'PHI @ SD UNDER_7' can match two games with opposite results on the same date
    -- those must never be auto-flipped (we can't know which game it was). Sets
    p['outcome'] only when it resolves unambiguously."""
    market = (p.get("market") or "").lower()
    if market in ("home ml", "home_ml"): market = "ml_home"
    elif market in ("away ml", "away_ml"): market = "ml_away"
    is_game_line = (("ml_home" in market) or ("ml_away" in market)
                    or re.fullmatch(r"(over|under)_\d+(?:\.\d+)?", market) is not None)
    if is_game_line:
        matchup = (p.get("player_or_matchup") or "").lower()
        matches = []
        for g in historical_mlb:
            if (g.get("date") or "")[:10] != p.get("date"): continue
            if not _mlb_same_game(matchup, g): continue
            if g.get("home_score") is None: continue
            matches.append(g)
        if not matches:
            return None
        graded = []
        for g in matches:
            home_s = g.get("home_score") or 0; away_s = g.get("away_score") or 0
            total = home_s + away_s
            if "over_" in market or "under_" in market:
                try: ln = float(market.split("_")[-1])
                except Exception: return None
                r = "push" if total == ln else ("won" if (("over_" in market) == (total > ln)) else "lost")
            elif "ml_home" in market:
                r = "won" if home_s > away_s else "lost"
            elif "ml_away" in market:
                r = "won" if away_s > home_s else "lost"
            else:
                return None
            graded.append((r, g))
        if len({r for r, _ in graded}) != 1:
            return None                      # doubleheader / conflicting -> don't flip
        g = graded[0][1]
        home_s = g.get("home_score") or 0; away_s = g.get("away_score") or 0
        total = home_s + away_s
        a_ab = g.get("away_abbrev", ""); h_ab = g.get("home_abbrev", "")
        p["outcome"] = {"final_score": f"{a_ab} {away_s} @ {h_ab} {home_s}",
                        "total_runs": total,
                        "verify": f"{a_ab} @ {h_ab}: final {away_s}-{home_s} (total {total}) on {p.get('date')}"}
        return graded[0][0]
    # Prop: require exactly one gradeable game that date (no doubleheader split).
    prec = by_name.get(_norm_name(p.get("player_or_matchup")))
    if not prec:
        return None
    same_day = [gm for gm in (prec.get("games") or [])
                if (gm.get("date") or "")[:10] == p.get("date") and gm.get("pa")]
    if len(same_day) != 1:
        return None
    return _grade_batter_prop(market, p, by_name)  # sets p["outcome"]


def _normalize_stakes(history: List[Dict[str, Any]]) -> int:
    """Every settled pick at the flat 1u stake the record states (2026-11-03,
    Brandon's call). Picks imported from the old locks history carried a
    fractional stake (~0.06u: a win paid +0.0456 at -136, a loss -0.062) --
    249 PrizePicks rows. Re-derive the payout at 1u from the graded price;
    idempotent, audit-stamped."""
    n = 0
    for p in history:
        if p.get("_bootstrapped_from") != "locks_history" or p.get("voided") or not p.get("settled"):
            continue
        res, px = p.get("result"), _price_american(p)
        if res not in ("won", "lost") or px is None:
            continue
        want = round((_american_to_decimal(px) or 1.0) - 1, 4) if res == "won" else -1.0
        cur = p.get("payout_units")
        if cur is None or abs(cur - want) < 1e-3:
            continue
        p["stake_normalized"] = {"at": dt.datetime.now().isoformat(timespec="seconds"), "from_payout": cur,
                                 "reason": "locks-history import carried a fractional stake; rescaled to the flat 1u"}
        p["payout_units"] = want
        n += 1
    return n


def _regrade_bball_wrong_game(history: List[Dict[str, Any]]) -> int:
    """NBA picks dated by the UTC date of tip-off (until 2026-11-03) could be
    graded against the WRONG game on a back-to-back: Scottie Barnes REB over
    6.5, TOR @ LAL played 11/1, was dated 11/2 and settled 'won' off the 11/2
    TOR @ LAC box (15 reb); vs the right game he had 6 -> lost. Re-grade every
    settled NBA pick still inside the box-log window with the matchup-aware
    grader; flip only on a definite disagreement, with an audit entry."""
    by = {_norm_name(k): v for k, v in (_load(os.path.join(DATA_DIR, "nba_player_gamelogs.json")).get("by_name") or {}).items()}
    games = _load(os.path.join(DATA_DIR, "nba_historical.json")).get("games") or []
    if len(by) < 150:
        return 0
    n = 0
    for p in history:
        if str(p.get("sport") or "").upper() != "NBA" or not p.get("settled") or p.get("voided"):
            continue
        if p.get("result") not in ("won", "lost"):
            continue
        q = {k: v for k, v in p.items() if k != "outcome"}
        r = _grade_wnba_pick(q, by, games)
        if r not in ("won", "lost") or r == p["result"]:
            continue
        prev = p["result"]
        dec = _american_to_decimal(_price_american(p))
        if dec is None:
            continue                       # no price -> never re-paid at a placeholder
        p["result"] = r
        p["payout_units"] = round(dec - 1, 4) if r == "won" else -1.0
        p["outcome"] = dict(q.get("outcome") or {}, check=f"re-graded from {prev}: wrong game (UTC-dated pick)")
        p.setdefault("resettle_log", []).append({
            "at": dt.datetime.now().isoformat(timespec="seconds"), "from": prev, "to": r,
            "reason": "graded against the wrong game (pick dated by UTC tip-off; matchup-checked re-grade)"})
        n += 1
    return n


def _regrade_nba_team_totals(history: List[Dict[str, Any]]) -> int:
    """(2026-12-26 audit) Re-grade every settled NBA team-total pick against the season's ESPN finals
    (game_finals_nba.json), so the grades made before the NYK/GSW/SAS/NOP/UTA aliases were added are
    corrected too: a home-team pick on those teams was graded on the away team's score (e.g. GSW (DAL @
    GSW) under 118.5 on 12/22: GS scored 118, graded off DAL's 128 as a loss). nba_historical.json keeps
    only about a week, so the wrong-game pass below cannot reach the older ones. Flips only on a definite
    disagreement, re-pays at the graded price, and logs each flip."""
    finals = _load(os.path.join(DATA_DIR, "game_finals_nba.json")).get("games") or []
    games = [{"date": g.get("date"), "home_abbrev": g.get("home"), "away_abbrev": g.get("away"),
              "home_score": g.get("home_score"), "away_score": g.get("away_score")}
             for g in finals if g.get("home") and g.get("away")]
    if len(games) < 100:
        return 0
    n = 0
    for p in history:
        if str(p.get("sport") or "").upper() != "NBA" or not p.get("settled") or p.get("voided"):
            continue
        if p.get("result") not in ("won", "lost"):
            continue
        stat, _line, _side = _bball_stat(p.get("market"))
        if stat not in ("_team_pts", "_home_total", "_away_total"):
            continue
        q = {k: v for k, v in p.items() if k != "outcome"}
        r = _grade_wnba_team_total(q, games)
        if r not in ("won", "lost") or r == p["result"]:
            continue
        dec = _american_to_decimal(_price_american(p))
        if dec is None:
            continue
        prev = p["result"]
        p["result"] = r
        p["payout_units"] = round(dec - 1, 4) if r == "won" else -1.0
        p["outcome"] = dict(q.get("outcome") or {}, check=f"re-graded from {prev}: team total read off the wrong team")
        p.setdefault("resettle_log", []).append({
            "at": dt.datetime.now().isoformat(timespec="seconds"), "from": prev, "to": r,
            "reason": "team total graded on the other team's score (NYK/GSW/SAS/NOP/UTA, or LA for the Clippers); re-graded vs ESPN final"})
        n += 1
    return n


def _regrade_nhl_wrong_game(history: List[Dict[str, Any]]) -> int:
    """(2026-12-26 audit) Re-grade settled NHL skater props whose recorded box row is dated before the
    pick, now that their own game's row is in the box log (about five days kept): Nic Dowd hits 12/18,
    Tanner Jeannot hits and Brandt Clarke blocks 12/22 were graded off a game two days earlier. Flips only
    when the new grade reads the row dated on the pick's own day; logs each flip."""
    by = {_norm_name(k): v for k, v in (_load(os.path.join(DATA_DIR, "nhl_player_gamelogs.json")).get("by_name") or {}).items()}
    games = _load(os.path.join(DATA_DIR, "nhl_historical.json")).get("games") or []
    if len(by) < 150:
        return 0
    n = 0
    for p in history:
        if str(p.get("sport") or "").upper() != "NHL" or not p.get("settled") or p.get("voided"):
            continue
        if p.get("result") not in ("won", "lost") or not isinstance(p.get("outcome"), dict):
            continue
        pdate = str(p.get("date") or "")[:10]
        old_v = str(p["outcome"].get("verify") or "")
        if "stat" not in p["outcome"] or not old_v or old_v.endswith(" on " + pdate):
            continue
        q = {k: v for k, v in p.items() if k != "outcome"}
        r = _grade_nhl_pick(q, by, games)
        new_v = str((q.get("outcome") or {}).get("verify") or "")
        if r not in ("won", "lost") or not new_v.endswith(" on " + pdate):
            continue
        if r == p["result"]:
            p["outcome"] = q["outcome"]          # same result: keep the right game's numbers on the record
            continue
        dec = _american_to_decimal(_price_american(p))
        if dec is None:
            continue
        prev = p["result"]
        p["result"] = r
        p["payout_units"] = round(dec - 1, 4) if r == "won" else -1.0
        p["outcome"] = dict(q["outcome"], check=f"re-graded from {prev}: graded off an earlier game")
        p.setdefault("resettle_log", []).append({
            "at": dt.datetime.now().isoformat(timespec="seconds"), "from": prev, "to": r,
            "reason": "graded off a box row from before the pick's game; re-graded vs the game on the pick date"})
        n += 1
    return n


def _resettle_on_revision(history: List[Dict[str, Any]]) -> int:
    """Re-grade every settled pick for a DEFINITIVELY-FINAL game against the
    current box score and correct any whose recorded result no longer matches.
    MLB revises hits/RBI/runs for a day or two after a game; without this pass the
    ledger keeps counting outcomes the current box score contradicts (the ~3% of
    grades flagged 'revised'). This makes net_units / hit_rate / ROI reflect the
    truth: we never carry a result the box score disagrees with. It updates
    result + payout_units, appends an audit entry to resettle_log, and refreshes
    outcome.check. Only games strictly before today are touched, so an in-progress
    or mid-revision feed can never cause churn. Returns the number flipped."""
    historical_mlb = _load(os.path.join(DATA_DIR, "historical_mlb.json")).get("games") or []
    gamelogs = _load(os.path.join(DATA_DIR, "player_gamelogs.json")).get("by_player_id") or {}
    by_name = {_norm_name(prec.get("name")): prec
               for prec in gamelogs.values() if isinstance(prec, dict)}
    today = dt.date.today()
    n_flip = 0
    for p in history:
        if not p.get("settled") or p.get("voided"):
            continue
        try:
            gd = dt.date.fromisoformat((p.get("date") or "")[:10])
        except Exception:
            continue
        if gd >= today:                      # only definitively-final games
            continue
        recomputed = _regrade_strict(p, historical_mlb, by_name)  # ambiguous -> None
        if not recomputed or not isinstance(p.get("outcome"), dict):
            continue
        prev = p.get("result")
        if recomputed == prev:
            p["outcome"]["check"] = "verified"
            continue
        # Current box score disagrees with what we recorded -> re-settle to truth.
        decimal_odds = _american_to_decimal(_price_american(p))
        if decimal_odds is None:
            continue                       # no price -> never re-paid at a placeholder
        p["result"] = recomputed
        p["payout_units"] = (round(decimal_odds - 1, 4) if recomputed == "won"
                             else (-1.0 if recomputed == "lost" else 0.0))
        p.setdefault("resettle_log", []).append({
            "at": dt.datetime.now().isoformat(timespec="seconds"),
            "from": prev, "to": recomputed,
            "reason": "stat revised after settlement; re-graded vs current box score",
        })
        p["outcome"]["check"] = f"verified (re-settled from {prev} after stat revision)"
        n_flip += 1
    return n_flip


def _wager_key(p) -> tuple:
    """A pick's WAGER identity -- what bet this is, independent of which board
    surfaced it or which day it was snapshotted. One wager = one position.
    CASE-INSENSITIVE (2026-08-14): sharp_strong emits 'ml_away' while the boards
    emit 'ML_AWAY' -- with a case-sensitive key the same lost moneyline counted
    TWICE (three double-counted losses found in the 8/10-8/13 window alone).
    SEMANTIC CANONICALIZATION (2026-08-17): '{TEAM}_ML' (e.g. WSN_ML) is the
    same wager as ml_away/ml_home for that side of the matchup -- twin boards
    emitted both vocabularies for one bet, which double-counted it the moment
    both copies graded."""
    mk = _safe_id(p.get("market")).lower()
    # 'HOME ML'/'AWAY ML' (rlm_strong's space vocab, 2026-09-02) is the same
    # wager as ml_home/ml_away -- canonicalize so twin copies collapse.
    if mk in ("home ml", "home_ml"):
        mk = "ml_home"
    elif mk in ("away ml", "away_ml"):
        mk = "ml_away"
    m = re.fullmatch(r"([a-z]{2,4})_ml", mk)
    if m and mk not in ("ml_home", "ml_away"):
        mu = str(p.get("player_or_matchup") or "").lower()
        away, _, home = [s.strip() for s in mu.partition("@")]
        team = m.group(1)
        if "@" in mu and team:
            if away == team or away.startswith(team) or team.startswith(away):
                mk = "ml_away"
            elif home == team or home.startswith(team) or team.startswith(home):
                mk = "ml_home"
    return (_safe_id(p.get("sport")).lower(), _safe_id(p.get("player_or_matchup")).lower(), mk)



ARCHIVE_PATH = os.path.join(DATA_DIR, "ledger_archive.json")


def _archive_evicted(picks: List[Dict[str, Any]]) -> int:
    """Append evicted picks to a COLD ARCHIVE before they leave the ledger.

    Eviction used to be destructive: a row that fell out of the MAX_PICKS
    window was gone from the artifact forever, so the published settled count
    could silently shrink as the window slid (the 2026-07-06 erosion, and again
    on 2026-09-03 once the voided rows ran out). Bounding the working file is
    fine -- destroying settled results is not.

    Only a compact projection is kept (identity + outcome + payout), roughly a
    tenth the size of a full row, which is everything needed to recompute the
    all-time record or audit any single graded pick. Settled rows are archived;
    voided and never-graded pendings carry no signal and are simply dropped.
    """
    keep = [p for p in picks if p.get("settled") and not p.get("voided")]
    if not keep:
        return 0
    prev = _load(ARCHIVE_PATH)
    rows = prev.get("picks") or []
    seen = {r.get("pick_id") for r in rows}
    added = 0
    for p in keep:
        if p.get("pick_id") in seen:
            continue
        rows.append({
            "pick_id": p.get("pick_id"),
            "source": p.get("source"),
            "also_sources": p.get("also_sources"),   # curated attribution survives eviction
            "sport": p.get("sport"),
            "date": p.get("date"),
            "player_or_matchup": p.get("player_or_matchup"),
            "market": p.get("market"),
            "prob": p.get("prob"),
            "fair_american": p.get("fair_american"),
            "book_american": p.get("book_american"),
            "result": p.get("result"),
            "payout_units": p.get("payout_units"),
            "settled_at": p.get("settled_at"),
            "p_predicted": p.get("p_predicted"),
            "price_provenance": p.get("price_provenance"),   # survives eviction (2026-11-03)
            "repriced": p.get("repriced"),
            "origin": "evicted",
        })
        seen.add(p.get("pick_id"))
        added += 1
    payload = {
        "note": ("Cold archive of SETTLED picks evicted from the working ledger "
                 "when it exceeded MAX_PICKS. Compact by design; nothing here is "
                 "deleted. The live headline record is computed on the working "
                 "ledger, so these rows are the part of the history that has "
                 "aged out of that window -- reported separately, never dropped."),
        "n_picks": len(rows),
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "picks": rows,
    }
    try:
        with open(ARCHIVE_PATH, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
    except OSError:
        return 0
    print(f"  archived {added} evicted settled pick(s) -> data/ledger_archive.json "
          f"({len(rows)} total)")
    return added


def _collapse_duplicate_wagers(history) -> int:
    """One wager must count ONCE in the public record. Two historical leak paths
    violated that (caught by the 2026-07-11 site audit):

      1. EVENT RE-ADDS: pick_id includes the snapshot date, so a FUTURE event that
         sits on a board for days (a UFC fight, a golf outright, a tennis match)
         re-entered daily as a "new" pick -- then every copy settled against the
         same result. fight_r1_finish_yes showed 182 settled "picks" that were 26
         distinct fights (one fight counted 13x), injecting ~+244u of phantom
         profit that inflated the durable-book / curated headlines and even the
         calibration fit.
      2. TWIN BOARDS: the same wager recorded the same day by two sources
         (top_25_board AND lock_of_day) -> different pick_id -> both settled
         (~+105u double-counted on MLB props).

    Collapse: group SETTLED non-void picks by (wager identity + identical outcome
    payload) -- byte-identical outcomes mean the same physical result, so this
    can never merge two genuinely different games. Keep the FIRST copy (earliest
    settled_at/recorded_at); VOID the extras (audit trail preserved -- rows stay,
    flagged) so every downstream consumer recomputes honestly. Also collapses
    PENDING dups of the same wager (keep earliest). Idempotent."""
    n = 0
    # settled dups: same wager + same outcome payload
    groups: Dict[tuple, List[Dict[str, Any]]] = {}
    for p in history:
        if not p.get("settled") or p.get("voided") or not p.get("outcome"):
            continue
        k = _wager_key(p) + (json.dumps(p["outcome"], sort_keys=True, default=str),)
        groups.setdefault(k, []).append(p)
    for k, g in groups.items():
        if len(g) < 2:
            continue
        g.sort(key=lambda x: (x.get("settled_at") or "", x.get("recorded_at") or "", x.get("date") or ""))
        for extra in g[1:]:
            extra["voided"] = True
            extra["voided_at"] = dt.datetime.now().isoformat(timespec="seconds")
            extra["voided_reason"] = ("duplicate wager: same event/bet recorded more than once "
                                      "(event re-add or twin board); collapsed to the first copy")
            n += 1
    # pending dups: same wager awaiting settlement more than once
    pend: Dict[tuple, List[Dict[str, Any]]] = {}
    for p in history:
        if p.get("settled") or p.get("voided"):
            continue
        pend.setdefault(_wager_key(p), []).append(p)
    for k, g in pend.items():
        if len(g) < 2:
            continue
        g.sort(key=lambda x: (x.get("recorded_at") or "", x.get("date") or ""))
        for extra in g[1:]:
            extra["voided"] = True
            extra["voided_at"] = dt.datetime.now().isoformat(timespec="seconds")
            extra["voided_reason"] = "duplicate wager: same bet already pending; collapsed to the first copy"
            n += 1
    # SAME-DAY settled dups (2026-08-14): the byte-identical-outcome pass above
    # misses copies whose outcome payloads differ in formatting (case-variant
    # market strings graded through different source paths -- e.g. top_25_board's
    # ML_AWAY vs sharp_strong's ml_away for the same game). Same wager + same
    # GAME DATE + same result is one position by definition for daily sports;
    # event re-adds (different snapshot dates) stay covered by the outcome-JSON
    # pass, so this adds no risk there.
    sday: Dict[tuple, List[Dict[str, Any]]] = {}
    for p in history:
        if not p.get("settled") or p.get("voided") or not p.get("result"):
            continue
        sday.setdefault(_wager_key(p) + ((p.get("date") or "")[:10], p["result"]), []).append(p)
    for k, g in sday.items():
        if len(g) < 2:
            continue
        g.sort(key=lambda x: (x.get("recorded_at") or "", x.get("settled_at") or ""))
        for extra in g[1:]:
            extra["voided"] = True
            extra["voided_at"] = dt.datetime.now().isoformat(timespec="seconds")
            extra["voided_reason"] = ("duplicate wager: same-day same-result copy "
                                      "(case-variant market); collapsed to the first copy")
            n += 1
    return n


def run() -> Dict[str, Any]:
    state = _load(OUT)
    history = state.get("picks") or []
    existing_ids = {p.get("pick_id") for p in history}

    # Bootstrap: import yesterday's already-settled locks if we haven't yet
    n_bootstrapped = _bootstrap_from_locks_history(history, existing_ids)

    # Collect today's picks from every source
    today_picks = _block_dropped_markets(
        _block_unpriced(_block_past_dated(_block_inactive_players(_collect_picks_from_sources()))))
    if STARTED_BLOCKED:
        print(f"  started gate: {len(STARTED_BLOCKED)} pick(s) on games already live/final -- not logged")
    if PAST_DATE_BLOCKED:
        print(f"  past-date gate: {len(PAST_DATE_BLOCKED)} pick(s) dated before today (ET) -- not logged")
    if UNPRICED_BLOCKED:
        print(f"  price gate: {len(UNPRICED_BLOCKED)} pick(s) with no real price (placeholder -110) -- not logged")
    if INACTIVE_BLOCKED:
        print(f"  activity gate: {len(INACTIVE_BLOCKED)} NFL/NHL player props on players not playing -- not logged")
    if DROPPED_MARKET_BLOCKED:
        print(f"  dropped-market gate: {len(DROPPED_MARKET_BLOCKED)} pick(s) in a dropped market "
              "(NBA_DROPPED_MARKETS) -- not logged")
    n_added = 0
    now_iso = dt.datetime.now().isoformat(timespec="seconds")

    # ADD-GUARD (one wager = one position): skip a pick whose WAGER is already on
    # the book. (a) Same wager PENDING -- blocks a future event (UFC fight, golf
    # outright, tennis match) re-entering daily while it sits on a board, and a
    # twin board re-recording the same bet the same day. (b) Same wager SETTLED
    # within 14 days, for one-off EVENT sports only -- a stale board can't re-add
    # a fight that already happened. Daily sports (MLB etc.) are exempt from (b):
    # the same player+market tomorrow is a genuinely new game.
    _EVENT_SPORTS = {"ufc", "golf", "tennis", "cs", "boxing", "f1"}
    _cutoff = (dt.date.today() - dt.timedelta(days=14)).isoformat()
    _open_by_key: Dict[tuple, Dict[str, Any]] = {}
    for _p in history:
        if not _p.get("settled") and not _p.get("voided"):
            _open_by_key.setdefault(_wager_key(_p), _p)
    _open_wagers = set(_open_by_key)
    _recent_event_wagers = {
        _wager_key(p) for p in history
        if p.get("settled") and not p.get("voided")
        and _safe_id(p.get("sport")) in _EVENT_SPORTS
        and str(p.get("settled_at") or "")[:10] >= _cutoff
    }
    n_dup_blocked = 0
    for p in today_picks:
        if p["pick_id"] in existing_ids: continue
        wk = _wager_key(p)
        if wk in _open_wagers or wk in _recent_event_wagers:
            n_dup_blocked += 1
            # ATTRIBUTION: one wager = one position, but the record must still know
            # every board that OFFERED the wager while it was open. Without this,
            # whichever feed runs first keeps sole credit -- post-guard, the curated
            # book silently drained to game-lines-only exactly this way (the boards'
            # prop copies were skipped because an experimental feed recorded the
            # same wager minutes earlier). Stamp the kept OPEN copy; never touch
            # settled picks (a wager that settled before a board re-offered it was
            # genuinely not on that board while actionable).
            kept = _open_by_key.get(wk)
            src = p.get("source")
            if kept is not None and src and src != kept.get("source"):
                also = kept.setdefault("also_sources", [])
                if src not in also:
                    also.append(src)
            # (2026-11-12 review) a board tag carries what the board SHOWED: its price, grade and
            # score. The kept row may have been logged hours or days earlier at another price, so
            # stamp the board's own numbers once -- the board's FIRST sight wins (game day for a
            # lean; any day for a desk pick, which is taken when the edge appears). The Alpha
            # price / grade / score come from the locked list and always win.
            if kept is not None and src in ("board_pick", "board_alpha"):
                for k in ("board_price", "board_grade", "board_score", "alpha_price"):
                    if p.get(k) is not None and kept.get(k) is None:
                        kept[k] = p[k]
                # the Alpha price is the LOCKED price, which never changes: it always wins
                # (this also corrects a row stamped from a current line before the fix above)
                if src == "board_alpha":
                    for k in ("alpha_price", "alpha_grade", "alpha_score"):
                        if p.get(k) is not None and kept.get(k) != p[k]:
                            kept[k] = p[k]
            continue
        p["recorded_at"] = now_iso
        history.append(p)
        existing_ids.add(p["pick_id"])
        _open_wagers.add(wk)
        _open_by_key.setdefault(wk, p)
        n_added += 1

    # Backfill newly-carried fields onto PENDING picks collected before a
    # collector learned to stamp them (the dedup above skips re-collection, so
    # without this an upgrade only reaches tomorrow's picks). Never touches
    # settled picks or overwrites an existing value.
    today_by_id = {p["pick_id"]: p for p in today_picks}
    for p in history:
        if p.get("settled") or p.get("voided"):
            continue
        fresh = today_by_id.get(p.get("pick_id"))
        if fresh and fresh.get("projection") is not None and p.get("projection") is None:
            p["projection"] = fresh["projection"]

    # Retire preseason NFL props BEFORE settlement -- a preseason pick must
    # never grade into the record (see _void_preseason_nfl).
    n_preseason_voided = _void_preseason_nfl(history)
    # Placeholder-priced moneylines -> the real DK line, every build (idempotent;
    # see ml_reprice.apply_ledger for why this can't be a one-shot).
    try:
        import ml_reprice as _mr
        _rp = _mr.apply_ledger(history, _is_mlb_moneyline_market)
        if any(_rp.values()):
            print(f"  moneyline re-price: {_rp}")
    except Exception as _e:
        print(f"  [warn] moneyline re-price skipped: {_e!r}")
    n_preseason_voided += _void_preseason_nhl(history)
    n_preseason_voided += _void_preseason_mlb(history)

    # Retire the series-conflated RLM picks BEFORE settlement (2026-09-02,
    # idempotent): every rlm_strong pick dated on/before the fix never named a
    # real single game (open/close compared across DIFFERENT games of a series,
    # off a stale May snapshot cache) -- 0 of 75 ever settled. They must never
    # grade; dated rows from the fixed producer (game_date, same-day moves)
    # settle normally.
    n_rlm_voided = 0
    for p in history:
        if (str(p.get("source") or "") == "rlm_strong" and not p.get("settled")
                and not p.get("voided") and str(p.get("date") or "") <= "2026-09-02"):
            p["voided"] = True
            p["voided_at"] = dt.datetime.now().isoformat(timespec="seconds")
            p["voided_reason"] = ("rlm date-conflation: open/close compared across "
                                  "different games of a series (matchup-keyed snapshot "
                                  "cache) -- no identifiable game; producer fixed 2026-09-02")
            n_rlm_voided += 1
    if n_rlm_voided:
        print(f"  voided {n_rlm_voided} series-conflated rlm_strong picks (no identifiable game)")

    # Settle anything pending
    n_newly_settled = _settle_picks(history)

    # A real outcome supersedes a prior stale void (e.g. picks voided before their
    # sport's grader shipped, then settled once it did). Run before the void sweep
    # + stats so nothing is counted as both settled and void.
    n_reconciled = _reconcile_settled_voids(history)

    # One wager = one position: void duplicate copies of the same settled event /
    # same pending bet (see _collapse_duplicate_wagers). Runs every cycle; the
    # first run is the big historical correction (~781 duplicate settled picks,
    # ~+335u of phantom profit, found by the 2026-07-11 audit).
    n_dups_collapsed = _collapse_duplicate_wagers(history)

    # Void picks that can never settle (no outcome feed, > VOID_AFTER_DAYS old)
    # so 'pending' stays honest and the ledger self-cleans.
    n_voided_this_run = _void_stale_pending(history)

    # Correct picks that were mis-graded as full-game totals (fabricated losses).
    n_corrected = _correct_misrouted_grades(history)

    # Backfill verifiable box-score outcomes onto settled picks (auditable record).
    n_outcomes = _attach_outcomes(history)

    # Re-settle any settled pick whose CURRENT box score now disagrees with the
    # recorded result (MLB stat revisions) so net_units / hit_rate / ROI reflect
    # the truth -- we never carry an outcome the box score contradicts.
    n_resettled = _resettle_on_revision(history)
    n_resettled += _regrade_nba_team_totals(history)   # before the wrong-game pass, so its audit reason is the right one
    n_resettled += _regrade_bball_wrong_game(history)
    n_resettled += _regrade_nhl_wrong_game(history)
    try:   # (2026-12-26) closing DraftKings price on priced NHL/NBA picks whose game started
        import real_prices as _rpx
        _nc = _rpx.attach_close_prices(history)
        if _nc:
            print(f"  real prices: {_nc} closing price(s) stamped")
    except Exception as _e:
        print(f"  [warn] closing-price stamp skipped: {_e!r}")
    n_stake_norm = _normalize_stakes(history)
    n_prov = _backfill_provenance(history)
    try:   # the archive is not rebuilt by the ledger: stamp it in place
        _arch_doc = _load(ARCHIVE_PATH)
        _n_arch_prov = _backfill_provenance(_arch_doc.get("picks") or [])
        if _n_arch_prov:
            with open(ARCHIVE_PATH, "w", encoding="utf-8") as _f:
                json.dump(_arch_doc, _f, indent=2)
        n_prov += _n_arch_prov
    except Exception as _e:
        print(f"  [warn] archive provenance stamp skipped: {_e!r}")
    if n_prov:
        print(f"  price provenance: {n_prov} row(s) stamped")
    if n_stake_norm:
        print(f"  stake normalization: {n_stake_norm} pick(s) rescaled to the flat 1u stake")

    if len(history) > MAX_PICKS:
        # Evict SIGNAL-FREE entries first -- never settled history while any exist.
        # The old tail-cut (history[-MAX_PICKS:]) chopped the OLDEST entries, which
        # are settled track record, while thousands of voided picks survived --
        # settled count was eroding ~170/day at the cap (caught 2026-07-06 when
        # n_settled fell 6526 -> 6357 with 2,840 voided hogging the window).
        # Priority: (1) voided picks, oldest first (excluded from every stat);
        # (2) stale pendings >14d old that will never grade (dead events);
        # (3) only then the original oldest-first tail cut, as last resort.
        overflow = len(history) - MAX_PICKS
        stale_cutoff = (dt.date.today() - dt.timedelta(days=14)).isoformat()
        voided_idx = [i for i, p in enumerate(history) if p.get("voided")]
        stale_pend_idx = [i for i, p in enumerate(history)
                          if not p.get("voided") and not p.get("settled")
                          and (p.get("date") or "9999") < stale_cutoff]
        drop = set(voided_idx[:overflow])
        if len(drop) < overflow:
            drop |= set(stale_pend_idx[:overflow - len(drop)])
        if drop:
            _archive_evicted([p for i, p in enumerate(history) if i in drop])
            history = [p for i, p in enumerate(history) if i not in drop]
        if len(history) > MAX_PICKS:
            # LOSSLESS TAIL-CUT (2026-09-08): this branch drops SETTLED history,
            # so the rows are archived compactly before they leave the working
            # ledger. A settled result must never be destroyed just because the
            # window moved -- it is the public record.
            _archive_evicted(history[:len(history) - MAX_PICKS])
            history = history[-MAX_PICKS:]

    # Honest prob at the SOURCE: stamp each pick's calibrated probability ADDITIVELY
    # from its raw p_predicted (which stays untouched -- see _calibrated_prob). Done
    # over all of history each run so the field always reflects the current best
    # transform (it sharpens as more outcomes settle). Picks with no usable raw prob
    # (pure signal-score sources: consensus, unders, sharp-money-following) get no
    # stamp. This is the ledger half of "make the model honest upstream".
    n_calibrated = 0
    for p in history:
        cal = _calibrated_prob(p.get("p_predicted") if p.get("p_predicted") is not None
                               else p.get("prob"), p.get("market"), p.get("sport"))
        if cal is not None:
            p["p_calibrated"] = cal
            n_calibrated += 1

    # Aggregate stats (void is neither settled nor pending -- excluded from both).
    # NOTE the voided check: since the duplicate-wager collapse, a pick can be BOTH
    # settled and voided (a dup copy of an already-counted wager) -- those must not
    # count in the record, or the summary re-inflates by exactly the phantom units
    # the collapse removed.
    settled = [p for p in history if p.get("settled") and not p.get("voided")]
    pending = [p for p in history if not p.get("settled") and not p.get("voided")]
    n_void = sum(1 for p in history if p.get("voided"))
    # ALL-TIME HEADLINE (Brandon's call, 2026-10-23): the record is the working
    # ledger PLUS the cold archive -- the settled picks the old tail-cut eviction
    # destroyed (recovered from git) and anything the lossless eviction moves out.
    # `working` keeps the ledger-only set for the family evidence/calibration
    # blocks, which describe the CURRENT model and stay on the working window.
    working = settled
    _live_ids = {p.get("pick_id") for p in history}
    archived = [r for r in (_load(ARCHIVE_PATH).get("picks") or [])
                if r.get("result") in ("won", "lost", "push") and not r.get("voided")
                and r.get("pick_id") not in _live_ids]
    settled = working + archived
    wins = sum(1 for p in settled if p["result"] == "won")
    losses = sum(1 for p in settled if p["result"] == "lost")
    pushes = sum(1 for p in settled if p["result"] == "push")
    n_decided = wins + losses
    hit_rate = round(wins / n_decided, 4) if n_decided > 0 else None
    net_units = round(sum((p.get("payout_units") or 0) for p in settled), 3)
    n_risked = sum(1 for p in settled if p["result"] != "push")
    roi_pct = round(net_units / n_risked * 100, 2) if n_risked > 0 else None

    # ---- CURATED ("Alpha") rollup: the featured/recommended plays only, to
    #      compare against the full all-signals firehose above. This is the
    #      honest "what you'd actually bet" record. Experimental prop feeds are
    #      tracked to train the model but are NOT recommended plays.
    _CURATED_PREFIXES = ("lock_of_day", "top_25_board", "whale_", "consensus_hit",
                         "sharp_", "mlb_under_alert", "pod")

    def _is_curated(src):
        s = src or ""
        return any(s == pre or s.startswith(pre) for pre in _CURATED_PREFIXES)

    def _is_pp(p):
        return str(p.get("market") or "").startswith("PP_") or str(p.get("sport") or "").upper() == "MLB-PP"

    def _is_curated_pick(p):
        # A wager counts as curated if the copy the guard kept came from a curated
        # source OR if a curated board offered the same wager while it was open
        # (also_sources, stamped by the ADD-GUARD). One row either way -- attribution
        # only, never a double count.
        # PRIZEPICKS (2026-11-03, Brandon's call): PrizePicks props have no
        # sportsbook price -- they were graded at PrizePicks' per-leg break-even
        # (-136, a 2-pick Power Play) and a single leg is not bettable. They
        # leave the curated headline (graded at real book prices only) and keep
        # their own labelled line (`prizepicks` below).
        if _is_pp(p):
            return False
        # (2026-11-12 review) a row logged as a lean / board bet stays out of the curated book
        # even if a curated board (pod) later offers the same wager: it was logged at the
        # lean's price, as a lean. Conservative on purpose.
        if p.get("source") in ("sport_lean", "board_pick", "board_alpha"):
            return False
        if _is_curated(p.get("source")):
            return True
        return any(_is_curated(s) for s in (p.get("also_sources") or ()))

    cur = [p for p in settled if _is_curated_pick(p)]
    c_wins = sum(1 for p in cur if p["result"] == "won")
    c_losses = sum(1 for p in cur if p["result"] == "lost")
    c_pushes = sum(1 for p in cur if p["result"] == "push")
    c_dec = c_wins + c_losses
    c_net = round(sum((p.get("payout_units") or 0) for p in cur), 3)
    c_risked = sum(1 for p in cur if p["result"] != "push")
    curated = {
        "n_settled": len(cur),
        "wins": c_wins, "losses": c_losses, "pushes": c_pushes,
        "hit_rate": round(c_wins / c_dec, 4) if c_dec else None,
        "net_units": c_net,
        "roi_pct": round(c_net / c_risked * 100, 2) if c_risked else None,
        "sources": sorted({p.get("source") for p in cur}),
        "definition": ("Featured/recommended plays only -- Lock of the Day, Top 25, "
                       "Whale, Sharp, Consensus (hit), Under Alerts, POD. Excludes the "
                       "experimental prop feeds, which are tracked to train the model, "
                       "not bet."),
    }

    # PRICE CLASS BREAKDOWN (2026-11-03): A = timestamped book price, B =
    # reconstructed / untimestamped book price, C = no sportsbook price.
    def _by_class(rows):
        out = {}
        for p in rows:
            k = ((p.get("price_provenance") or {}).get("class")) or "C"
            b = out.setdefault(k, {"n": 0, "wins": 0, "losses": 0, "net_units": 0.0})
            b["n"] += 1
            b["wins"] += p["result"] == "won"
            b["losses"] += p["result"] == "lost"
            b["net_units"] += (p.get("payout_units") or 0)
        for b in out.values():
            b["net_units"] = round(b["net_units"], 3)     # round once, so classes sum to the headline
            d = b["wins"] + b["losses"]
            b["roi_pct"] = round(b["net_units"] / d * 100, 2) if d else None
        return out
    by_price_class = {"all": _by_class(settled), "curated": _by_class(cur),
                      "legend": {"A": "sportsbook price from a timestamped snapshot at pick time",
                                 "B": "sportsbook price reconstructed from a pre-game snapshot, or stamped without a timestamp",
                                 "C": "no sportsbook price (model's own fair odds, PrizePicks break-even) -- excluded from claims at sportsbook prices"}}

    pp = [p for p in settled if _is_pp(p) and (_is_curated(p.get("source"))
                                                or any(_is_curated(x) for x in (p.get("also_sources") or ())))]
    pp_w = sum(1 for p in pp if p["result"] == "won")
    pp_l = sum(1 for p in pp if p["result"] == "lost")
    pp_net = round(sum((p.get("payout_units") or 0) for p in pp), 3)
    pp_risk = sum(1 for p in pp if p["result"] != "push")
    prizepicks = {
        "n_settled": len(pp), "wins": pp_w, "losses": pp_l,
        "hit_rate": round(pp_w / (pp_w + pp_l), 4) if (pp_w + pp_l) else None,
        "net_units": pp_net, "roi_pct": round(pp_net / pp_risk * 100, 2) if pp_risk else None,
        "first_date": min((str(p.get("date"))[:10] for p in pp), default=None),
        "last_date": max((str(p.get("date"))[:10] for p in pp), default=None),
        "definition": ("Curated PrizePicks props (Lock of the Day / Top 25), graded at PrizePicks' per-leg "
                       "break-even of -136 (a 2-pick Power Play pays 3x). Not a sportsbook price, and a "
                       "single leg cannot be bet alone -- so this is its own line, never part of the "
                       "curated headline (split out 2026-11-03)."),
    }

    # MODEL LEANS (2026-11-11): the per-sport play on a day a desk has no EV
    # pick (source "sport_lean"). Not curated, not an edge -- so it gets its own
    # public line: the forward record of every lean actually logged, at the
    # DraftKings price it was logged at, with the most recent results.
    sport_leans = _sport_leans_block(history)
    sport_plays = _sport_plays_block(history)
    board_block = _board_block(history)

    # RECENT FORM (trailing 30 days by pick date): the all-time number alone
    # invites "did we get worse?" confusion whenever its average drifts a point
    # -- surface the recent window beside it so drift always has context.
    _cut30 = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    cur30 = [p for p in cur if (p.get("date") or "") >= _cut30]
    c30_w = sum(1 for p in cur30 if p["result"] == "won")
    c30_l = sum(1 for p in cur30 if p["result"] == "lost")
    c30_net = round(sum((p.get("payout_units") or 0) for p in cur30), 3)
    c30_risked = sum(1 for p in cur30 if p["result"] != "push")
    curated["last_30"] = {
        "wins": c30_w, "losses": c30_l,
        "net_units": c30_net,
        "roi_pct": round(c30_net / c30_risked * 100, 2) if c30_risked else None,
        "hit_rate": round(c30_w / (c30_w + c30_l), 4) if (c30_w + c30_l) else None,
    }

    # The pre-2026-10-23 basis (working ledger only), kept beside the all-time
    # headline so the restatement is auditable line by line.
    def _rec(rows):
        w_ = sum(1 for p in rows if p["result"] == "won")
        l_ = sum(1 for p in rows if p["result"] == "lost")
        n_ = round(sum((p.get("payout_units") or 0) for p in rows), 3)
        r_ = sum(1 for p in rows if p["result"] != "push")
        return {"n_settled": len(rows), "wins": w_, "losses": l_, "net_units": n_,
                "roi_pct": round(n_ / r_ * 100, 2) if r_ else None}
    _working_only = {"all": _rec(working), "curated": _rec([p for p in working if _is_curated_pick(p)])}

    # Per-source breakdown
    by_source: Dict[str, Dict[str, Any]] = {}
    for p in settled:
        s = p.get("source") or "?"
        b = by_source.setdefault(s, {"n": 0, "wins": 0, "losses": 0, "pushes": 0, "net_units": 0.0})
        b["n"] += 1
        if p["result"] == "won": b["wins"] += 1
        elif p["result"] == "lost": b["losses"] += 1
        elif p["result"] == "push": b["pushes"] += 1
        b["net_units"] = round(b["net_units"] + (p.get("payout_units") or 0), 3)
    for s, b in by_source.items():
        d = b["wins"] + b["losses"]
        b["hit_rate"] = round(b["wins"] / d, 4) if d > 0 else None
        b["roi_pct"] = round(b["net_units"] / max(1, d) * 100, 2) if d > 0 else None
    # 2026-11-03: lock_of_day's "338-60 +188u" was 295-52 PrizePicks props at
    # PP's break-even. Each source carries its record at SPORTSBOOK prices
    # (class A/B, PrizePicks excluded) beside the all-rows total.
    for s, b in by_source.items():
        rows = [p for p in settled if (p.get("source") or "?") == s]
        b["by_price_class"] = _by_class(rows)
        bk = [p for p in rows if not _is_pp(p)
              and ((p.get("price_provenance") or {}).get("class") or "C") in ("A", "B")]
        bw = sum(p["result"] == "won" for p in bk)
        bl = sum(p["result"] == "lost" for p in bk)
        bn = round(sum((p.get("payout_units") or 0) for p in bk), 3)
        b["sportsbook"] = {"wins": bw, "losses": bl, "net_units": bn,
                           "roi_pct": round(bn / (bw + bl) * 100, 2) if (bw + bl) else None}

    # FAMILY EVIDENCE excludes retired-model NFL props (judged from 10/23
    # forward): prob_calibration's curation reads these two blocks.
    import prob_calibration as _pc
    judged = [p for p in working if _pc.judged(p)]

    # By market family
    by_mkt: Dict[str, Dict[str, Any]] = {}
    for p in judged:
        m = _market_family(p.get("market"), p.get("sport"))
        b = by_mkt.setdefault(m, {"n": 0, "wins": 0, "losses": 0, "pushes": 0, "net_units": 0.0})
        b["n"] += 1
        if p["result"] == "won": b["wins"] += 1
        elif p["result"] == "lost": b["losses"] += 1
        elif p["result"] == "push": b["pushes"] += 1
        b["net_units"] = round(b["net_units"] + (p.get("payout_units") or 0), 3)
    for m, b in by_mkt.items():
        d = b["wins"] + b["losses"]
        b["hit_rate"] = round(b["wins"] / d, 4) if d > 0 else None

    # By CANONICAL family -- same as by_market_family but with duplicate-named
    # bets POOLED (mlb_hr_0.5_over collects 1_plus_hr + to_hit_hr_yes + ...), so
    # the learning loop weights on all the evidence for a bet, not 3 fragments.
    # by_market_family is kept alongside for back-compat / stat continuity.
    by_canon: Dict[str, Dict[str, Any]] = {}
    for p in judged:
        cm = _canon_family(p.get("market"), p.get("sport"))
        b = by_canon.setdefault(cm, {"n": 0, "wins": 0, "losses": 0, "pushes": 0, "net_units": 0.0})
        b["n"] += 1
        if p["result"] == "won": b["wins"] += 1
        elif p["result"] == "lost": b["losses"] += 1
        elif p["result"] == "push": b["pushes"] += 1
        b["net_units"] = round(b["net_units"] + (p.get("payout_units") or 0), 3)
    for cm, b in by_canon.items():
        d = b["wins"] + b["losses"]
        b["hit_rate"] = round(b["wins"] / d, 4) if d > 0 else None

    # NFL PROPS, TWO LINES (2026-10-23): the record before and after the form
    # rule changed. Never summed into one headline; by_sport NFL stays the
    # all-picks total for coverage.
    nfl_by_model: Dict[str, Dict[str, Any]] = {}
    for p in history:
        r = _pc.model_rule(p)
        if not r:
            continue
        b = nfl_by_model.setdefault(r, {"n": 0, "settled": 0, "wins": 0, "losses": 0, "pushes": 0,
                                        "pending": 0, "void": 0, "net_units": 0.0})
        b["n"] += 1
        if p.get("voided"):
            b["void"] += 1
        elif p.get("settled"):
            b["settled"] += 1
            if p["result"] == "won": b["wins"] += 1
            elif p["result"] == "lost": b["losses"] += 1
            elif p["result"] == "push": b["pushes"] += 1
            b["net_units"] = round(b["net_units"] + (p.get("payout_units") or 0), 3)
            # (2026-11-03) calibration: these props pay at the model's OWN fair
            # odds, so the honest read is hit rate vs avg predicted probability
            # over the decided (W/L) picks -- additive, nothing else changes.
            if p["result"] in ("won", "lost") and isinstance(p.get("p_predicted"), (int, float)):
                b["_p_sum"] = b.get("_p_sum", 0.0) + float(p["p_predicted"])
                b["_p_n"] = b.get("_p_n", 0) + 1
        else:
            b["pending"] += 1
    for r, b in nfl_by_model.items():
        d = b["wins"] + b["losses"]
        b["hit_rate"] = round(b["wins"] / d, 4) if d else None
        b["roi_pct"] = round(b["net_units"] / d * 100, 2) if d else None
        _pn = b.pop("_p_n", 0); _ps = b.pop("_p_sum", 0.0)
        b["n_with_p"] = _pn                                          # (2026-11-03)
        b["avg_p_predicted"] = round(_ps / _pn, 4) if _pn else None  # (2026-11-03)
        b["label"] = ("from 11/3 -- calibrated line selection (judged)" if r == "form_v3"
                      else "10/23-11/2 -- season-to-date form (judged)" if r == "form_v2"
                      else "before 10/23 -- one-game form (retired; record only)")
    nfl_props_by_model = {"cutoff": _pc.NFL_FORM_V2_FROM, "current": "form_v3", "lines": nfl_by_model,
                          "note": ("NFL props are judged from 10/23 forward: the simulator's form rule "
                                   "changed, so earlier picks are a different model. They stay on the "
                                   "record as their own line and never feed a family verdict.")}

    # By sport -- over ALL picks (not just settled) so coverage gaps surface: a
    # sport with many picks but 0 settled has no outcome feed wired yet. Carries
    # pending + void counts and ROI alongside the W-L record.
    by_sport: Dict[str, Dict[str, Any]] = {}
    for p in history + [dict(r, settled=True) for r in archived]:   # all-time, archive included
        sp = (p.get("sport") or "?").upper()
        b = by_sport.setdefault(sp, {"n": 0, "settled": 0, "wins": 0, "losses": 0,
                                     "pushes": 0, "pending": 0, "void": 0, "net_units": 0.0,
                                     "_src": set()})
        b["n"] += 1
        b["_src"].add((p.get("source") or "?").split("_over_")[0].split("_under_")[0])
        if p.get("voided"):
            b["void"] += 1
        elif p.get("settled"):
            b["settled"] += 1
            if p["result"] == "won": b["wins"] += 1
            elif p["result"] == "lost": b["losses"] += 1
            elif p["result"] == "push": b["pushes"] += 1
            # (2026-12-26) sum unrounded, round once below: rounding the running
            # total at every pick drifted the record line (NHL +0.10u, NBA -0.07u).
            b["net_units"] += (p.get("payout_units") or 0)
        else:
            b["pending"] += 1
    for sp, b in by_sport.items():
        b["net_units"] = round(b["net_units"], 3)
        d = b["wins"] + b["losses"]
        b["hit_rate"] = round(b["wins"] / d, 4) if d > 0 else None
        b["roi_pct"] = round(b["net_units"] / d * 100, 2) if d > 0 else None
        b["markets"] = len(b.pop("_src"))   # distinct market types graded for this sport

    # Last 7 days
    today = dt.date.today()
    last_7 = []
    for p in settled:
        try:
            d = dt.date.fromisoformat(p.get("date") or "")
            if (today - d).days <= 7: last_7.append(p)
        except Exception: continue
    l7_w = sum(1 for p in last_7 if p["result"] == "won")
    l7_l = sum(1 for p in last_7 if p["result"] == "lost")
    l7_net = round(sum((p.get("payout_units") or 0) for p in last_7), 3)

    # Calibrated-reliability readout: does the honest (recalibrated) prob track the
    # settled outcomes better than the raw model prob? Both scored against the SAME
    # outcomes; p_predicted is the raw input, p_calibrated the stamped honest prob.
    # IN-SAMPLE (the transform is fit on this same ledger) -- the held-out 70/30
    # validation lives in recalibration_map.json. Surfaced so the track-record page
    # can show the model is honest at the source, not just at display.
    calibrated_reliability = None
    try:
        import calibration as _cal
        r_raw, r_cal, r_y = [], [], []
        for p in working:          # the current model's calibration, not the archive's
            if p.get("result") not in ("won", "lost"):
                continue
            raw = p.get("p_predicted") if p.get("p_predicted") is not None else p.get("prob")
            try:
                rv = float(raw)
            except (TypeError, ValueError):
                continue
            if not (0.0 < rv < 1.0):
                continue
            cv = p.get("p_calibrated")
            r_raw.append(rv)
            r_cal.append(float(cv) if cv is not None else rv)
            r_y.append(1 if p["result"] == "won" else 0)
        if len(r_y) >= 50:
            calibrated_reliability = {
                "n": len(r_y),
                "ece_raw": round(_cal.expected_calibration_error(r_raw, r_y, 10), 4),
                "ece_calibrated": round(_cal.expected_calibration_error(r_cal, r_y, 10), 4),
                "brier_raw": round(_cal.brier_score(r_raw, r_y), 5),
                "brier_calibrated": round(_cal.brier_score(r_cal, r_y), 5),
                "note": ("In-sample over the settled ledger (the isotonic transform is fit on "
                         "these same outcomes); held-out 70/30 validation is in "
                         "recalibration_map.json. p_predicted = raw model prob (kept untouched "
                         "for the learning loop); p_calibrated = honest prob stamped per pick. "
                         "Lower ECE/Brier on the calibrated column = the displayed % is truer."),
            }
    except Exception:
        calibrated_reliability = None

    payload = {
        "generated_at": now_iso,
        "stake_assumption": "1u flat per pick",
        "total_picks": len(history),
        "n_settled": len(settled),
        "n_pending": len(pending),
        "n_void": n_void,
        "wins": wins, "losses": losses, "pushes": pushes,
        "hit_rate": hit_rate,
        "net_units": net_units,
        "roi_pct": roi_pct,
        "n_calibrated_picks": n_calibrated,
        "calibrated_reliability": calibrated_reliability,
        "curated": curated,
        "prizepicks": prizepicks,
        "sport_leans": sport_leans,
        "sport_plays": sport_plays,
        "board": board_block,
        "by_price_class": by_price_class,
        "headline_basis": "all-time: working ledger + data/ledger_archive.json",
        "working_ledger_only": _working_only,
        "price_corrections": _price_corrections(history),
        "stale_sources_skipped": list(STALE_SOURCES_SKIPPED),
        "inactive_player_props_blocked": len(INACTIVE_BLOCKED),
        "started_game_picks_blocked": len(STARTED_BLOCKED),
        "past_dated_picks_blocked": len(PAST_DATE_BLOCKED),
        "unpriced_picks_blocked": len(UNPRICED_BLOCKED),
        "restatement": {
            "date": "2026-10-23",
            "note": ("The headline became ALL-TIME on 2026-10-23. 5,946 settled picks that the old "
                     "tail-cut eviction had destroyed (May-June 2026, the 07-06 erosion and the run-up "
                     "to 09-03) were rebuilt from git history at each pick's final state, with today's "
                     "duplicate-wager rule re-applied, and folded back in. They are mostly the raw "
                     "May-June MLB prop firehose (2,961-2,983, -1,256.9u), so the firehose ROI fell; "
                     "the curated record changed by the curated picks among them. Before this date the "
                     "published numbers covered the working window only -- working_ledger_only keeps "
                     "that basis."),
            "n_archived_in_headline": len(archived),
        },
        "n_added_this_run": n_added,
        "n_newly_settled_this_run": n_newly_settled,
        "n_resettled_this_run": n_resettled,
        "n_voided_this_run": n_voided_this_run,
        "n_duplicates_collapsed_this_run": n_dups_collapsed,
        "n_duplicate_adds_blocked_this_run": n_dup_blocked,
        "n_reconciled_settled_voids": n_reconciled,
        "n_bootstrapped_from_locks_history": n_bootstrapped,
        "by_source": by_source,
        "by_market_family": by_mkt,
        "by_canonical": by_canon,
        "by_sport": by_sport,
        "nfl_props_by_model": nfl_props_by_model,
        "last_7_days": {
            "wins": l7_w, "losses": l7_l, "net_units": l7_net,
            "hit_rate": round(l7_w / max(1, l7_w + l7_l), 4) if (l7_w + l7_l) > 0 else None,
        },
        "picks": history,
        "note": ("Unified pick ledger -- records every pick the model "
                  "surfaces (top_25 board, whales, consensus, unders, "
                  "sharp action, locks, POD) and settles each against "
                  "actual outcomes. Per-source W-L feeds back into "
                  "calibration so the model learns which modules are "
                  "reliable. THIS is the training signal."),
    }
    os.makedirs(DATA_DIR, exist_ok=True)
    # TRIPWIRE (defense-in-depth): the settled count only ever GROWS (picks settle, never
    # un-settle), so a large DROP means the prior ledger failed to load (corruption / parse
    # error) and we're about to reset from scratch -- which wiped 6,500 settled picks once
    # (2026-06-29). Compare against an independent high-water sidecar that survives a
    # corrupted ledger, and refuse to overwrite the good files with a catastrophic shrink.
    # Count only non-void settled (duplicate-collapsed copies are settled+voided
    # and don't belong in the record; the 50% threshold absorbs the one-time step
    # down from the collapse itself).
    new_settled = sum(1 for p in history if p.get("settled") and not p.get("voided"))
    _hw_path = os.path.join(DATA_DIR, "ledger_highwater.json")
    try:
        _hw = int(((json.load(open(_hw_path, encoding="utf-8")) or {}).get("max_settled") or 0))
    except Exception:
        _hw = 0
    if _hw > 200 and new_settled < _hw * 0.5:
        print(f"[all_picks_tracker] ABORT WRITE: settled would drop {_hw} (high-water) -> "
              f"{new_settled} (>50%); corrupted/empty load suspected. Existing ledger + "
              f"summary left UNTOUCHED for recovery.")
        return payload
    with open(OUT, "w") as f: json.dump(payload, f, indent=2)
    # Compact summary (all rollups, minus the multi-MB picks array) so the public
    # track-record page renders by-sport / by-source without pulling the full ledger.
    # ARCHIVE VISIBILITY (2026-09-08): settled rows that aged out of the
    # MAX_PICKS window live in the cold archive. The headline record is still
    # computed on the working ledger ONLY -- merging the archive in would
    # silently restate every published number -- but the counts are surfaced
    # here so "aged out of the window" can never masquerade as "never happened".
    _arch = _load(ARCHIVE_PATH)
    _arows = _arch.get("picks") or []
    if _arows:
        _aw = sum(1 for r in _arows if r.get("result") == "won")
        _al = sum(1 for r in _arows if r.get("result") == "lost")
        payload["archived_history"] = {
            "n_settled": len(_arows), "wins": _aw, "losses": _al,
            "net_units": round(sum(float(r.get("payout_units") or 0) for r in _arows), 2),
            "oldest": min((str(r.get("date") or "") for r in _arows), default=None),
            "newest": max((str(r.get("date") or "") for r in _arows), default=None),
            "note": ("Settled picks no longer in the working ledger (recovered tail-cut "
                     "history + lossless evictions). INCLUDED in the all-time headline "
                     "since 2026-10-23 (see restatement); kept in full at "
                     "data/ledger_archive.json."),
        }

    summary = {k: v for k, v in payload.items() if k != "picks"}
    with open(os.path.join(DATA_DIR, "ledger_summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    try:  # advance the high-water mark only after a healthy write
        with open(_hw_path, "w", encoding="utf-8") as f:
            json.dump({"max_settled": max(_hw, new_settled)}, f)
    except Exception:
        pass
    return payload


if __name__ == "__main__":
    p = run()
    print(f"All-picks ledger: {p['total_picks']} total picks ({p['n_settled']} settled, {p['n_pending']} pending)")
    print(f"  This run: +{p['n_added_this_run']} new, +{p['n_newly_settled_this_run']} newly settled, "
          f"{p.get('n_resettled_this_run', 0)} re-settled (stat revisions corrected)")
    if p['hit_rate'] is not None:
        print(f"  All: {p['wins']}-{p['losses']}-{p['pushes']} ({p['hit_rate']*100:.1f}%) | net {p['net_units']:+.2f}u | ROI {p['roi_pct']:+.1f}%")
    print(f"  Calibrated prob stamped on {p.get('n_calibrated_picks', 0)} picks (additive; p_predicted kept raw)")
    cr = p.get("calibrated_reliability")
    if cr:
        print(f"  Reliability (n={cr['n']}): ECE raw {cr['ece_raw']} -> calibrated {cr['ece_calibrated']} | "
              f"Brier {cr['brier_raw']} -> {cr['brier_calibrated']}  (in-sample)")
    print(f"\n  Per-source:")
    for src, b in sorted(p['by_source'].items(), key=lambda kv: -kv[1]['n'])[:15]:
        hr = b.get('hit_rate')
        hr_s = f"{hr*100:.1f}%" if hr is not None else "—"
        print(f"    {src:28s}  n={b['n']:3d}  {b['wins']}-{b['losses']}  hit {hr_s:6s}  net {b['net_units']:+.2f}u")
