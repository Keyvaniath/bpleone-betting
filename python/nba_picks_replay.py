"""
EdgeStat -- replay of the NBA team pick programs over the held-out days (2026-12-27).

Question: if nba_pace_adjusted / nba_team_alts_props / nba_team_total_props had used the team-by-team
projections (nba_team_projections.Projector) instead of the flat 115.2 and the static 2024-25 table,
what would they have picked on the held-out days, and how would those picks have done?

Rules, fixed before any result was looked at (no tuning after):
  * Window: the projections study's held-out window, ET game dates after TRAIN_END (2026-11-30)
    through the last final in data/game_finals_nba.json.
  * Slate for a date = every NBA game that was played on it (game_finals_nba.json).
  * NEW picks: the pick programs' own build_rows() code, unchanged probability rules, fed by the
    Projector (fixed PICK_PARAMS, games finished BEFORE that date only -- fit() refuses anything else).
    Each candidate goes through all_picks_tracker's intake gate (_is_dropped_market); the alt
    home-team overs it stops are graded for information but are not "logged".
  * OLD picks: the ledger's own picks as actually logged (sources nba_alts_* / nba_tt_*, both the
    working ledger and the archive), by the grader's game date, with the ledger's own grades and units.
    Also, for a same-games comparison, OLD logic replayed on the same slate (flat 115.2 / static table).
  * Grading: final score vs the pick's line (game_finals_nba.json). Units at 1u flat, paid at the
    pick's own model price (fair_american), which is how the site grades these picks.
  * Real price: DraftKings prices for NBA TEAM-total markets are not in the repo (dk_lines_nba.json
    and espn_odds keep game total / spread / moneyline only), so no pick can be graded at a real price
    for its exact market. As a clearly-labelled stand-in only: the same side against DK's implied team
    total (close game total and spread, captured within 60 minutes of tip) at -110.
  * Luck test: skill_meter.stats (null = every pick's price was fair; z = units / sd).

Reads only committed data; writes data/nba_picks_replay.json and, with --html, a self-contained page.
Touches no ledger, grade, NFL or NHL file. Analysis only: EdgeStat never places bets.

    python python/nba_picks_replay.py [--out PATH] [--html PATH ...]
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import html
import json
import os
import random
import re
from typing import Any, Dict, List, Optional, Tuple

import all_picks_tracker as apt
import nba_pace_adjusted as npa
import nba_team_alts_props as nta
import nba_team_projections as ntp
import nba_team_total_props as ntt
import skill_meter as sm

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "..", "data")
OUT = os.path.join(DATA_DIR, "nba_picks_replay.json")
SEED = 20261227
STANDIN_PRICE = -110

KINDS = [("alt_home_over", "Alt home-team total, over (stopped)"),
         ("alt_away_over", "Alt away-team total, over"),
         ("alt_other", "Other alt lines (unders)"),
         ("tt_under", "Team-total unders"),
         ("tt_over", "Team-total overs")]


def kind_of(market: str) -> str:
    m = str(market or "").upper()
    if m.startswith("HOME_TOTAL_OVER"):
        return "alt_home_over"
    if m.startswith("AWAY_TOTAL_OVER"):
        return "alt_away_over"
    if m.startswith("HOME_TOTAL_") or m.startswith("AWAY_TOTAL_"):
        return "alt_other"
    if m.startswith("TEAM_PTS_UNDER"):
        return "tt_under"
    if m.startswith("TEAM_PTS_OVER"):
        return "tt_over"
    return "other"


def line_of(market: str) -> Optional[float]:
    m = re.search(r"_(\d+(?:\.\d+)?)$", str(market or ""))
    return float(m.group(1)) if m else None


def payout(won: Optional[bool], american: Any) -> Optional[float]:
    dec = sm.decimal_odds(american)
    if won is None or dec is None:
        return None
    return round(dec - 1, 4) if won else -1.0


# ------------------------------------------------------------------ slate -----
def window(finals: List[Dict[str, Any]]) -> List[str]:
    return sorted({g["date"] for g in finals if g["season"] == ntp.CURRENT_SEASON and g["date"] > ntp.TRAIN_END})


def state_rows(games: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Finals of one date -> the nba_state.json shape the pick programs read (full names, pre-game)."""
    return [{"home_team": ntp.CODE_TO_FULL[g["home"]], "away_team": ntp.CODE_TO_FULL[g["away"]],
             "date": g["date"], "status": "scheduled"} for g in games]


class StaticProjector:
    """The OLD numbers, for the same-games replay: flat 115.2 for the alt program (what the broken
    lookup produced), the static 2024-25 table for the team-total program."""

    def __init__(self, mode: str):
        self.mode = mode

    def project(self, home, away, et_date):
        hc, ac = ntp.team_code(home), ntp.team_code(away)
        if not hc or not ac:
            return None
        if self.mode == "flat":
            return ntp.FLAT_TEAM, ntp.FLAT_TEAM
        return ntp.static_projection(hc, ac)

    def n_games_before(self, et_date):
        return 0


def candidates(state: List[Dict[str, Any]], proj_pace, proj_tt) -> List[Dict[str, Any]]:
    """Run the three programs' build_rows on one slate; return tracker-style candidates."""
    pace_rows = npa.build_rows(state, proj_pace)["rows"]
    alts = nta.build_rows(pace_rows)
    tt = ntt.build_rows(state, proj_tt)["rows"]
    out = []
    for r in alts:
        bm = r.get("best_market") or {}
        if r["edge_class"].startswith("STRONG") and bm.get("p"):
            out.append({"program": "alts", "sport": "NBA", "market": bm["market"], "prob": bm["p"],
                        "fair_american": bm["fair_odds"], "home": ntp.team_code(r["home_team"]),
                        "away": ntp.team_code(r["away_team"]),
                        "team_side": "home" if bm["market"].upper().startswith("HOME") else "away",
                        "proj": r["home_pts_proj"] if bm["market"].upper().startswith("HOME") else r["away_pts_proj"]})
    for r in tt:
        bm = r.get("best_market") or {}
        if r["edge_class"].startswith("STRONG") and bm.get("p"):
            hc, ac = (ntp.team_code(r["team"]), ntp.team_code(r["opp"]))
            if r["side"] == "away":
                hc, ac = ac, hc
            out.append({"program": "tt", "sport": "NBA", "market": bm["market"], "prob": bm["p"],
                        "fair_american": bm["fair_odds"], "home": hc, "away": ac, "team_side": r["side"],
                        "proj": r["projected_pts"]})
    for c in out:
        c["kind"] = kind_of(c["market"])
        c["line"] = line_of(c["market"])
        c["side"] = "over" if "_OVER_" in c["market"].upper() else "under"
        c["stopped"] = bool(apt._is_dropped_market(c))
    return out


def grade(c: Dict[str, Any], g: Dict[str, Any], closes: Dict[Tuple[str, str, str], Dict[str, Any]]) -> Dict[str, Any]:
    score = g["hs"] if c["team_side"] == "home" else g["as"]
    won = (score > c["line"]) if c["side"] == "over" else (score < c["line"])
    row = {**c, "date": g["date"], "score": score, "won": won, "units": payout(won, c["fair_american"])}
    row.update(standin(c, g["date"], score, closes))
    return row


def standin(c: Dict[str, Any], date: str, score: Optional[float], closes) -> Dict[str, Any]:
    cl = closes.get((date, c.get("home"), c.get("away"))) or {}
    if not cl.get("real_close") or score is None:
        return {"si_line": None, "si_result": None, "si_units": None}
    line = cl["home_tt"] if c["team_side"] == "home" else cl["away_tt"]
    if score == line:
        return {"si_line": line, "si_result": "push", "si_units": 0.0}
    won = (score > line) if c["side"] == "over" else (score < line)
    return {"si_line": round(line, 2), "si_result": "won" if won else "lost",
            "si_units": payout(won, STANDIN_PRICE)}


# ------------------------------------------------------------------ ledger ----
def ledger_old(dates: List[str], closes, paths: Optional[List[str]] = None) -> Dict[str, Any]:
    paths = paths or [os.path.join(DATA_DIR, "all_picks_ledger.json"), os.path.join(DATA_DIR, "ledger_archive.json")]
    seen, picks = set(), []
    for p in paths:
        for x in (ntp._load(p).get("picks") or []):
            s = str(x.get("source", ""))
            if (s.startswith("nba_alts") or s.startswith("nba_tt")) and x.get("pick_id") not in seen:
                seen.add(x.get("pick_id"))
                picks.append(x)
    lo, hi = dates[0], dates[-1]
    rows, counts = [], collections.Counter()
    for x in picks:
        o = x.get("outcome") or {}
        vd = str(o.get("verify") or "").rsplit(" on ", 1)
        gdate = vd[1][:10] if len(vd) == 2 and len(vd[1]) >= 10 else x.get("date")
        if not gdate or gdate < lo or gdate > hi:
            continue
        if x.get("voided") or x.get("result") == "void":
            counts["void"] += 1
            continue
        if not x.get("settled") or x.get("result") not in ("won", "lost"):
            counts[str(x.get("result") or "pending")] += 1
            continue
        fs = str(o.get("final_score") or "")
        mt = re.match(r"^(.*?)\s+(\d+)\s+@\s+(.*?)\s+(\d+)$", fs)
        home = away = None
        if mt:
            away, home = ntp.team_code(mt.group(1)), ntp.team_code(mt.group(3))
        market = x.get("market") or ""
        k = kind_of(market)
        side = "over" if "_OVER" in market.upper() else "under"
        if k.startswith("alt"):
            team_side = "home" if market.upper().startswith("HOME") else "away"
        else:  # nba_tt: "TOR (TOR @ ORL)" -> the team is the away side when it is listed first
            team = str(x.get("player_or_matchup") or "").split(" (")[0].strip()
            team_side = "away" if ntp.team_code(team) == away else "home"
        c = {"program": "alts" if k.startswith("alt") else "tt", "market": market, "kind": k, "side": side,
             "prob": x.get("prob") or x.get("p_predicted"), "fair_american": apt._price_american(x),
             "home": home, "away": away, "team_side": team_side, "line": line_of(market),
             "stopped": k == "alt_home_over"}
        won = x["result"] == "won"
        score = o.get("team_total")
        row = {**c, "date": gdate, "won": won, "units": float(x.get("payout_units") or 0.0), "score": score,
               "book_priced": x.get("book_american") is not None}
        row.update(standin(c, gdate, score, closes))
        rows.append(row)
    return {"rows": rows, "not_graded": dict(counts)}


# ------------------------------------------------------------------ summary ---
def summarize(rows: List[Dict[str, Any]], rng: random.Random) -> Dict[str, Any]:
    def block(rs):
        mrows = [{"won": r["won"], "units": r["units"], "dec": sm.decimal_odds(r["fair_american"]),
                  "date": r["date"], "book": 0, "p_pred": r.get("prob"), "side": r["side"]}
                 for r in rs if r.get("units") is not None and sm.decimal_odds(r["fair_american"])]
        st = sm.stats(mrows, rng)
        si = [r for r in rs if r.get("si_result") in ("won", "lost")]
        srows = [{"won": r["si_result"] == "won", "units": r["si_units"], "dec": sm.decimal_odds(STANDIN_PRICE),
                  "date": r["date"], "book": 1, "p_pred": None, "side": r["side"]} for r in si]
        ss = sm.stats(srows, rng)
        n_push = sum(1 for r in rs if r.get("si_result") == "push")
        return {
            "n": st["n"], "wins": st["wins"], "losses": st["losses"],
            "hit_pct": st.get("hit_pct"), "expected_hit_pct": st.get("avg_pred_pct"),
            "units_model": st["units"], "z_model": st.get("z"), "p_model": st.get("p"),
            "ci90_units_model": st.get("ci90_units"), "n_days": st.get("n_days"),
            "verdict_model": luck_text(st, "its own odds"),
            "real_price_n": 0,
            "standin": {"n": ss["n"], "n_push": n_push, "wins": ss["wins"], "losses": ss["losses"],
                        "hit_pct": ss.get("hit_pct"), "units": ss["units"], "z": ss.get("z"), "p": ss.get("p"),
                        "verdict": luck_text(ss, "a -110 price at DraftKings' implied team number")},
        }
    out = {"all": block(rows), "logged": block([r for r in rows if not r["stopped"]]),
           "stopped": block([r for r in rows if r["stopped"]]), "by_kind": {}}
    for k, _ in KINDS:
        out["by_kind"][k] = block([r for r in rows if r["kind"] == k])
    return out


def luck_text(st: Dict[str, Any], against: str) -> str:
    n = st.get("n") or 0
    if n == 0:
        return "No picks."
    if n < sm.MIN_TEST_N:
        return "Too few picks to test (%d)." % n
    z = st.get("z") or 0.0
    own = against == "its own odds"
    if z <= -2:
        return ("Wins less often than its own odds say, by more than luck explains (z %.1f): the odds were too short."
                % z if own else "Loses more than luck explains against %s (z %.1f)." % (against, z))
    if z >= 2:
        return ("Wins more often than its own odds say, by more than luck explains (z %.1f): the odds were off, "
                "which says nothing about beating a sportsbook." % z if own else
                "Beats %s by more than luck explains (z %.1f)." % (against, z))
    return ("Results match its own odds within luck (z %.1f)." % z if own else
            "No better than chance against %s (z %.1f)." % (against, z))


def build() -> Dict[str, Any]:
    finals = ntp.load_finals()
    dates = window(finals)
    closes = ntp.close_lines()
    by_date = collections.defaultdict(list)
    for g in finals:
        if g["season"] == ntp.CURRENT_SEASON and g["date"] in set(dates):
            by_date[g["date"]].append(g)
    finals_by_key = {(g["date"], g["home"], g["away"]): g for d in dates for g in by_date[d]}
    proj = ntp.Projector(finals)
    flat, static = StaticProjector("flat"), StaticProjector("static")
    new_rows, oldrep_rows = [], []
    for d in dates:
        st = state_rows(by_date[d])
        for c in candidates(st, proj, proj):
            new_rows.append(grade(c, finals_by_key[(d, c["home"], c["away"])], closes))
        for c in candidates(st, flat, static):
            oldrep_rows.append(grade(c, finals_by_key[(d, c["home"], c["away"])], closes))
    old = ledger_old(dates, closes)
    rng = random.Random(SEED)
    res = {
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds"),
        "window": {"first": dates[0] if dates else None, "last": dates[-1] if dates else None,
                   "n_dates": len(dates), "n_games": sum(len(by_date[d]) for d in dates),
                   "train_end": ntp.TRAIN_END},
        "params": ntp.PICK_PARAMS,
        "rules": [
            "Held-out window of the projections study: ET game dates after %s." % ntp.TRAIN_END,
            "New picks: the pick programs' own code, unchanged probability rules, projections from games "
            "finished before each date only.",
            "Old picks: as logged in the ledger, with the ledger's own grades; plus the old logic replayed on the same games.",
            "Graded at each pick's own model price, 1 unit flat, as the site grades these picks.",
            "No real DraftKings price exists in the repo for NBA team-total markets, so real-price n = 0. "
            "Stand-in only: same side vs DraftKings' implied team total (close total and spread within 60 "
            "minutes of tip) at -110.",
            "Luck test: z = units / sd, null = every price was fair (Skill-or-luck page method).",
            "Nothing was tuned after seeing these results.",
        ],
        "old_ledger": {**summarize(old["rows"], rng), "not_graded": old["not_graded"]},
        "old_replayed": summarize(oldrep_rows, rng),
        "new": summarize(new_rows, rng),
        "stop": {"n": 0, "units_model": 0.0, "note": "No NBA team-total or alt picks logged; the projections page stays."},
        "new_daily": daily(new_rows),
        "sample_new": [{k: r[k] for k in ("date", "market", "home", "away", "team_side", "proj", "prob",
                                          "score", "won", "units", "stopped")} for r in new_rows[:8]],
    }
    return res


def daily(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    by = collections.OrderedDict()
    for r in sorted(rows, key=lambda r: r["date"]):
        if r["stopped"]:
            continue
        b = by.setdefault(r["date"], {"date": r["date"], "n": 0, "wins": 0, "units": 0.0})
        b["n"] += 1
        b["wins"] += int(r["won"])
        b["units"] = round(b["units"] + r["units"], 2)
    return list(by.values())


# -------------------------------------------------------------------- page ----
def _f(x, nd=1, sign=False):
    if x is None:
        return "&ndash;"
    s = ("%+." if sign else "%.") + str(nd) + "f"
    return (s % x).replace("-", "&minus;")


def render_html(d: Dict[str, Any]) -> str:
    w = d["window"]
    new, old, rep = d["new"], d["old_ledger"], d["old_replayed"]

    def card(title, sub, b, extra=""):
        lg = b["logged"]
        return f"""<section class="opt"><h2>{title}</h2><p class="sub">{sub}</p>
<div class="big">{_f(lg['units_model'], 1, True)}u <small>n={lg['n']}</small></div>
<p class="vd">{html.escape(verdict_line(lg))}</p>
<table><tr><th>Logged picks</th><td>{lg['n']}</td></tr>
<tr><th>Hit rate</th><td>{_f(lg['hit_pct'])}% <small>n={lg['n']}</small></td></tr>
<tr><th>Model expected</th><td>{_f(lg['expected_hit_pct'])}%</td></tr>
<tr><th>Units at model price</th><td>{_f(lg['units_model'], 1, True)} <small>n={lg['n']}</small></td></tr>
<tr><th>Luck test (model price)</th><td>z {_f(lg['z_model'], 1, True)} <small>n={lg['n']}</small></td></tr>
<tr><th>Real DraftKings price</th><td>none in data <small>n={lg['real_price_n']}</small></td></tr>
<tr><th>Stand-in at &minus;110</th><td>{_f(lg['standin']['units'], 1, True)}u, {_f(lg['standin']['hit_pct'])}% <small>n={lg['standin']['n']}</small></td></tr>
</table>{extra}</section>"""

    def kinds_table():
        head = "<tr><th>Kind</th><th>Old (ledger)</th><th>Old (same games)</th><th>New</th></tr>"
        body = ""
        for k, label in KINDS:
            cells = ""
            for src in (old, rep, new):
                b = src["by_kind"][k]
                cells += ("<td>&ndash; <small>n=0</small></td>" if b["n"] == 0 else
                          f"<td>{b['wins']}-{b['losses']}, {_f(b['hit_pct'])}% vs {_f(b['expected_hit_pct'])}%, "
                          f"{_f(b['units_model'], 1, True)}u <small>n={b['n']}</small></td>")
            body += f"<tr><th>{html.escape(label)}</th>{cells}</tr>"
        return f"<table class='kinds'>{head}{body}</table>"

    stop_card = f"""<section class="opt"><h2>Stop logging</h2><p class="sub">No NBA team-total or alt picks; keep only the projections page.</p>
<div class="big">0.0u <small>n=0</small></div>
<p class="vd">Costs nothing in units: no picks, no losses, no wins. Old (logged) on the same days was {_f(old['logged']['units_model'], 1, True)}u (n={old['logged']['n']}); new would be {_f(new['logged']['units_model'], 1, True)}u (n={new['logged']['n']}).</p>
<table><tr><th>Logged picks</th><td>0</td></tr><tr><th>Units</th><td>0.0 <small>n=0</small></td></tr>
<tr><th>Projections page</th><td>stays (nba-projections.html)</td></tr></table></section>"""

    payload = json.dumps(d, separators=(",", ":")).replace("</", "<\\/")
    stopped_new = new["stopped"]
    stopped_old = old["stopped"]
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>NBA team picks: replay of the held-out days · EdgeStat</title>
<meta name="description" content="Old vs new vs stop: the NBA team-total pick programs replayed on held-out days. Analysis only, 21+.">
<style>
:root{{--bg:#0d1117;--card:#161b22;--line:#30363d;--tx:#e6edf3;--mut:#9aa4af;--up:#3fb950;--dn:#f85149}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--tx);font:15px/1.45 -apple-system,Segoe UI,Roboto,sans-serif;padding:14px}}
main{{max-width:1180px;margin:0 auto}}h1{{font-size:21px;margin:4px 0 6px}}h2{{font-size:17px;margin:0 0 2px}}
.sub{{color:var(--mut);margin:0 0 8px;font-size:13.5px}}.top{{color:var(--mut);font-size:14px;margin:0 0 12px}}
.grid{{display:grid;grid-template-columns:1fr;gap:12px}}@media(min-width:900px){{.grid{{grid-template-columns:repeat(3,1fr)}}}}
.opt{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}}
.big{{font-size:28px;font-weight:700;white-space:nowrap}}.big small,small{{color:var(--mut);font-weight:400;font-size:12px;white-space:nowrap}}
.vd{{margin:4px 0 8px;font-size:14px}}table{{width:100%;border-collapse:collapse;font-size:13.5px}}
th,td{{text-align:left;padding:5px 4px;border-top:1px solid var(--line);vertical-align:top}}
.kinds{{min-width:620px}}.wrap{{overflow-x:auto}}.box{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;margin-top:12px}}
ul{{margin:4px 0 0 18px;padding:0}}li{{margin:2px 0;color:var(--mut);font-size:13.5px}}a{{color:#58a6ff}}
</style></head><body><main>
<h1>NBA team picks: old vs new vs stop</h1>
<p class="top">Held-out days {w['first']} to {w['last']} ({w['n_dates']} dates, {w['n_games']} games). The projections' settings were fixed on games through {w['train_end']}; nothing here was tuned after seeing results. Preview, not live. No bets are placed.</p>
<div class="box" style="margin:0 0 12px"><h2>Plain read</h2><ul>
<li>Units at the model's own price are not money: they only show whether the model's stated chances were right. The old table's +{_f(old['logged']['units_model'], 1)}u comes from a stale table that projected teams about 3.5 points high, which made its unders win more often than its own odds said.</li>
<li>The new projections' chances roughly match what happened ({_f(new['logged']['hit_pct'])}% vs {_f(new['logged']['expected_hit_pct'])}% expected, n={new['logged']['n']}).</li>
<li>No real DraftKings price exists for these markets (n=0). Against the stand-in, neither version beats chance, and old and new are the same bets there (every team's under), so the stand-in cannot tell them apart.</li>
<li>Recommendation: stop logging these picks and keep the projections page, because without a real price every logged unit is the model grading its own odds.</li></ul></div>
<div class="grid">
{card("Old (as logged)", "Flat 115.2 alt line and the static 2024-25 table, the picks the ledger actually holds. Alt home overs left out (stopped since Dec 27).", old)}
{card("New (team projections)", "Same pick rules, fed by team-by-team projections built only from games before each date.", new)}
{stop_card}
</div>
<div class="box"><h2>By kind (all picks, model price)</h2><p class="sub">won-lost, hit rate vs the model's own expected rate, units at model price, n.</p><div class="wrap">{kinds_table()}</div>
<p class="sub">Alt home-team overs are stopped at intake and would not be logged. Graded anyway for information: old {stopped_old['wins']}-{stopped_old['losses']}, {_f(stopped_old['units_model'], 1, True)}u (n={stopped_old['n']}); new {stopped_new['wins']}-{stopped_new['losses']}, {_f(stopped_new['units_model'], 1, True)}u (n={stopped_new['n']}). With the new projections the alt program still only ever picks the home over (its chance depends only on the offset, so the home side wins every tie), so it logs nothing.</p></div>
<div class="box"><h2>Real prices</h2><p class="sub">DraftKings team-total prices are not in EdgeStat's data, so none of these picks can be graded at a real price for its exact market (n=0 for every option). Stand-in only: the same side against DraftKings' implied team number (close total and spread, captured within 60 minutes of tip) at &minus;110.</p>
<table><tr><th></th><th>Stand-in result</th><th>Luck test</th></tr>
<tr><th>Old (as logged)</th><td>{_f(old['logged']['standin']['units'], 1, True)}u, {_f(old['logged']['standin']['hit_pct'])}% <small>n={old['logged']['standin']['n']}</small></td><td>{html.escape(old['logged']['standin']['verdict'])}</td></tr>
<tr><th>New</th><td>{_f(new['logged']['standin']['units'], 1, True)}u, {_f(new['logged']['standin']['hit_pct'])}% <small>n={new['logged']['standin']['n']}</small></td><td>{html.escape(new['logged']['standin']['verdict'])}</td></tr></table>
<p class="sub">Both programs bet every team's under, so on the same games the stand-in result is identical for old and new: the projection only moves the model's own line.</p></div>
<div class="box"><h2>Same games check</h2><p class="sub">The old logic replayed on exactly the games the new one saw (the ledger did not log a pick for every game).</p>
<table><tr><th>Old replayed, logged kinds</th><td>{rep['logged']['wins']}-{rep['logged']['losses']}, {_f(rep['logged']['hit_pct'])}% vs {_f(rep['logged']['expected_hit_pct'])}%, {_f(rep['logged']['units_model'], 1, True)}u <small>n={rep['logged']['n']}</small></td></tr>
<tr><th>New, logged kinds</th><td>{new['logged']['wins']}-{new['logged']['losses']}, {_f(new['logged']['hit_pct'])}% vs {_f(new['logged']['expected_hit_pct'])}%, {_f(new['logged']['units_model'], 1, True)}u <small>n={new['logged']['n']}</small></td></tr></table></div>
<div class="box"><h2>Rules</h2><ul>{''.join('<li>' + html.escape(r) + '</li>' for r in d['rules'])}</ul>
<p class="sub">Generated {d['generated_at']} UTC from committed data. Analysis only, 21+.</p></div>
<script type="application/json" id="replay-data">{payload}</script>
</main></body></html>
"""


def verdict_line(b: Dict[str, Any]) -> str:
    if b["n"] == 0:
        return "No picks."
    gap = (b["hit_pct"] or 0) - (b["expected_hit_pct"] or 0)
    s = "Hit %.1f%% vs the %.1f%% the model expected (%+.1f pts). " % (b["hit_pct"], b["expected_hit_pct"], gap)
    return s + b["verdict_model"]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--html", action="append", default=[])
    a = ap.parse_args(argv)
    d = build()
    with open(a.out, "w") as f:
        json.dump(d, f, indent=1)
    page = render_html(d)
    for p in a.html:
        with open(p, "w") as f:
            f.write(page)
    n, o = d["new"]["logged"], d["old_ledger"]["logged"]
    print(f"[nba-replay] {d['window']['first']}..{d['window']['last']}  old n={o['n']} {o['units_model']:+.1f}u  "
          f"new n={n['n']} {n['units_model']:+.1f}u -> {a.out}")


if __name__ == "__main__":
    main()
