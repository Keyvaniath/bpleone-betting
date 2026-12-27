"""
EdgeStat -- "Tonight in a minute" (2026-12-27): one phone card per NHL, NBA and NFL game on today's slate.

WHAT IT IS. A page to read before the games: for each game, the start time in Pacific, what the site's
game-line desk model already says (each team's chance to win), the real DraftKings line the board stores,
ONE plain sentence on where the two differ, and how that kind of pick has done so far with the honest
label from "Where it wins and loses" (Real leak / Real edge / Could be luck / Too few picks).

WHAT IT IS NOT. It picks nothing, grades nothing and logs nothing. Every number is read from files the
pipeline already writes:
  data/board.json        the day's games (ET date), the desk model's win probabilities, DraftKings'
                         moneyline / spread / total and its no-vig split, the desk's own pick or lean,
                         the goalie / QB / injury line, and The Board's graded record by sport (NFL label)
  data/wins_losses.json  the NHL / NBA record split by bet type, with its multiple-testing verdicts
  data/game_lines_desk.json  model version + verdict per desk, and the NFL desk's forward test (the record
                         its card on the NFL page publishes: every logged NFL desk moneyline pick)
  data/all_picks_ledger.json dates only: the span each record covers, and the other NBA picks the site
                         still logs (player props, and team totals while they are logged) on the latest
                         NBA date
No game is called a good bet; no stake is suggested. NFL is read-only here: nothing about the NFL desk's
picks or rules is touched, and its label is the desk's own forward test (wins_losses covers NHL/NBA only).

NBA (2026-12-27 wording fix). The NBA v3 GAME desk (moneyline) has the verdict "no edge" and logs no game
picks, but the site still logs other NBA picks every day from its prop modules: player props (PRA, free
throws, turnovers, threes, steals, blocks, combos...) and, unless they are stopped, team totals (nba_tt
team-total picks and nba_alts alt team totals). The card keeps the two apart.
WHICH NBA team picks are still logged is read from the tracker's own stop list (all_picks_tracker
_is_dropped_market / NBA_DROPPED_MARKETS), not written into the text: with the team totals stopped the card
says so (and names the last day one was logged; past ones keep their grades); with them logged it counts
them, and says they come from the team projections when nba_team_total_props.PROJECTION_SOURCE says so.
The alt home-total over stop (Dec 26) is always left out of the counts.

NFL record (2026-12-27). Two NFL records exist on the site and they count different things:
  * the NFL desk's forward test (game_lines_desk.json sports.nfl.forward_test; the NFL page's desk card):
    every NFL desk moneyline pick logged since Nov 1 (ledger source nfl_game_ml), at the logged DK price.
    The Dec 15 desk review's 36-37 (-6.48u) was this number on Dec 15.
  * The Board's NFL line (board.json results.by_sport.NFL; Track record): only the desk picks that were on
    The Board (it started Nov 15), grades A/B, at the board's game-day DK price.
The card uses the desk's own record and names The Board's line beside it.

"TODAY" is the US Eastern calendar date (the date the board and the leagues use); times are shown in
Pacific. If a sport has no game that date, the payload says so (and names its next listed date).

Not wired into the pipeline. One line in daily-pipeline.yml (after the board is built and wins_losses.py
has run) would keep it fresh:   python tonight_minute.py || echo "tonight_minute.py" >> "$RUNNER_TEMP/failed_steps.txt"

Run: python tonight_minute.py        (writes data/tonight_minute.json)
"""
from __future__ import annotations

import datetime as dt
import json
import os
from typing import Any, Dict, List, Optional

try:
    from zoneinfo import ZoneInfo
    PT = ZoneInfo("America/Los_Angeles")
    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover - zoneinfo ships with Python 3.9+
    PT = ET = None

from wins_losses import VERDICT_TAG

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
OUT = os.path.join(DATA_DIR, "tonight_minute.json")
SPORTS = ("NHL", "NBA", "NFL")
AGREE_PTS = 2            # whole-percent gap below this = "agree" (within a point)
BANNER = ("Paper test with no proven edge. Analysis only: EdgeStat places no bets, and nothing here is "
          "a recommendation.")

# kind of pick each card describes -> its row in wins_losses.json. The desks publish game-line
# moneylines (the win probability on every card, and every board pick / lean is ML_HOME / ML_AWAY).
KIND_OF_MARKET = {"ML_HOME": "moneyline", "ML_AWAY": "moneyline"}
WL_ROW = {("NHL", "moneyline"): "nhl:market:nhl_moneyline",
          ("NBA", "moneyline"): "nba:market:nba_moneyline"}
KIND_WORD = {"moneyline": "moneylines"}
DESK_NOTE = {
    "UNPROVEN": "Desk verdict: unproven. Its picks are a paper test at the DraftKings price.",
    "NO EDGE": ("Game desk verdict: no edge. On this season's games its model adds nothing to DraftKings' price, "
                "so the game desk logs no moneyline picks; the win chance shown is the raw model's."),
}
SPORT_DESK = {"NHL": "NHL game desk", "NBA": "NBA game desk", "NFL": "NFL desk"}
try:  # the markets the tracker no longer logs (Dec 26: NBA alt home-total overs)
    from all_picks_tracker import _is_dropped_market
except Exception:  # pragma: no cover
    def _is_dropped_market(p):
        return str(p.get("sport") or "").upper() == "NBA" and str(p.get("market") or "").upper().startswith("HOME_TOTAL_OVER")
LINEUP_WORD = {"goalies": "Goalies", "qbs": "QBs", "injuries": "Injuries"}
# The two NBA team-pick programs and every market they can write (see all_picks_tracker):
#   nba_team_total_props -> TEAM_PTS_OVER/UNDER     nba_team_alts_props -> HOME_/AWAY_TOTAL_OVER/UNDER
NBA_TEAM_MARKETS = ("TEAM_PTS_UNDER", "TEAM_PTS_OVER",
                    "HOME_TOTAL_UNDER", "AWAY_TOTAL_UNDER", "AWAY_TOTAL_OVER", "HOME_TOTAL_OVER")


def is_nba_team_market(market: Any) -> bool:
    m = str(market or "").upper()
    return any(m == pre or m.startswith(pre + "_") for pre in NBA_TEAM_MARKETS)


def nba_team_status() -> Dict[str, Any]:
    """Which NBA team-pick markets the tracker still logs (its own stop list decides), and whether the
    team-total program runs on the team projections (nba_team_total_props.PROJECTION_SOURCE)."""
    logged = [m for m in NBA_TEAM_MARKETS if not _is_dropped_market({"sport": "NBA", "market": m + "_110.5"})]
    try:
        import nba_team_total_props as _ntt
        proj = getattr(_ntt, "PROJECTION_SOURCE", None)
    except Exception:  # pragma: no cover
        proj = None
    return {"logged": logged, "team_totals_logged": bool(logged), "on_projections": bool(proj)}


# ---------------------------------------------------------------- small formatters
def parse_utc(s: Any) -> Optional[dt.datetime]:
    """'2026-12-27T20:00Z', '...T20:00:00Z', '...+00:00' or a naive UTC stamp -> aware UTC datetime."""
    if not s:
        return None
    t = str(s).strip().replace(" ", "T")
    if t.endswith("Z") or t.endswith("z"):
        t = t[:-1] + "+00:00"
    try:
        d = dt.datetime.fromisoformat(t)
    except ValueError:
        try:
            d = dt.datetime.strptime(t[:16], "%Y-%m-%dT%H:%M")
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return d.astimezone(dt.timezone.utc)


def pt_time(s: Any) -> Optional[str]:
    """UTC start -> '12:00 PM PT' (Pacific, daylight time handled by zoneinfo)."""
    d = parse_utc(s)
    if d is None or PT is None:
        return None
    p = d.astimezone(PT)
    return "%d:%02d %s PT" % ((p.hour % 12) or 12, p.minute, "AM" if p.hour < 12 else "PM")


def et_date(s: Any) -> Optional[str]:
    d = parse_utc(s)
    if d is None or ET is None:
        return None
    return d.astimezone(ET).strftime("%Y-%m-%d")


def day_label(ymd: Optional[str]) -> str:
    try:
        d = dt.date.fromisoformat(str(ymd))
    except (TypeError, ValueError):
        return str(ymd or "")
    return "%s, %s %d" % (d.strftime("%A"), d.strftime("%b"), d.day)


def am(x: Any) -> str:
    """American odds with a sign and a real minus: +130 / −155."""
    if x is None or x == "":
        return "—"
    v = float(x)
    v = int(v) if v == int(v) else v
    return ("+%s" % v) if v > 0 else ("−%s" % abs(v)) if v < 0 else "EVEN"


def line_num(x: Any) -> str:
    """A spread / total number: 5.5, +1.5, −7."""
    if x is None:
        return "—"
    v = float(x)
    s = ("%g" % abs(v))
    return ("+" + s) if v > 0 else ("−" + s) if v < 0 else "0"


def pct(p: Optional[float]) -> Optional[int]:
    return None if p is None else int(round(float(p) * 100))


def short_day(ymd: Any) -> str:
    """'2026-11-01' -> 'Nov 1'."""
    try:
        d = dt.date.fromisoformat(str(ymd)[:10])
    except (TypeError, ValueError):
        return str(ymd or "")
    return "%s %d" % (d.strftime("%b"), d.day)


def span(a: Any, b: Any) -> str:
    return "%s–%s" % (short_day(a), short_day(b)) if a and b else ""


# ---------------------------------------------------------------- one card's pieces
def model_probs(g: Dict[str, Any]) -> Optional[Dict[str, float]]:
    m = g.get("model") or {}
    ph, pa = m.get("p_home"), m.get("p_away")
    if ph is None and pa is None:
        return None
    if ph is None:
        ph = 1 - pa
    if pa is None:
        pa = 1 - ph
    return {"p_home": float(ph), "p_away": float(pa)}


def market_probs(g: Dict[str, Any]) -> Optional[Dict[str, float]]:
    """DraftKings' no-vig win probabilities (the board computes them from the stored moneyline)."""
    m = g.get("market") or {}
    ph, pa = m.get("p_home_no_vig"), m.get("p_away_no_vig")
    if ph is None or pa is None:
        return None
    return {"p_home": float(ph), "p_away": float(pa)}


def has_line(g: Dict[str, Any]) -> bool:
    o = g.get("odds") or {}
    return o.get("ml_home") is not None and o.get("ml_away") is not None


def line_text(g: Dict[str, Any]) -> Optional[Dict[str, str]]:
    """The stored DraftKings line in two short lines (moneyline; spread + total)."""
    if not has_line(g):
        return None
    o, a, h = g["odds"], g["away"], g["home"]
    sport = g.get("sport")
    ml = "%s %s · %s %s" % (a, am(o.get("ml_away")), h, am(o.get("ml_home")))
    rest = []
    sh = o.get("spread_home_line", o.get("spread_home"))
    if sh is not None:
        word = "Puck line" if sport == "NHL" else "Spread"
        fav = h if float(sh) < 0 else a
        fav_line = sh if float(sh) < 0 else o.get("spread_away_line", -float(sh))
        fav_price = o.get("spread_home_price") if float(sh) < 0 else o.get("spread_away_price")
        if float(sh) == 0:
            rest.append("%s pick'em" % word)
        else:
            rest.append("%s %s %s%s" % (word, fav, line_num(fav_line),
                                        (" (%s)" % am(fav_price)) if fav_price is not None else ""))
    if o.get("total") is not None:
        rest.append("Total %s%s" % (("%g" % float(o["total"])),
                                    (" (o %s / u %s)" % (am(o.get("over_price")), am(o.get("under_price"))))
                                    if o.get("over_price") is not None and o.get("under_price") is not None else ""))
    return {"moneyline": ml, "rest": " · ".join(rest), "book": o.get("book") or "DraftKings",
            "observed_at": o.get("observed_at")}


def model_text(g: Dict[str, Any], mp: Optional[Dict[str, float]]) -> str:
    if not mp:
        return "The desk model has no number for this game."
    return "%s %d%% · %s %d%% to win" % (g["away"], pct(mp["p_away"]), g["home"], pct(mp["p_home"]))


def diff_sentence(g: Dict[str, Any]) -> str:
    """ONE plain sentence on where the model and the stored DraftKings line differ (moneyline)."""
    mp, kp = model_probs(g), market_probs(g)
    if not mp:
        return "The desk model publishes no number for this game."
    if not has_line(g) or not kp:
        fav = g["home"] if mp["p_home"] >= mp["p_away"] else g["away"]
        return "No real line stored for this game; the model alone has %s at %d%% to win." % (
            fav, pct(max(mp["p_home"], mp["p_away"])))
    # compare the two numbers exactly as the card prints them (whole percents), so the sentence adds up
    gap = pct(mp["p_home"]) - pct(kp["p_home"])
    if abs(gap) < AGREE_PTS:
        fav_home = kp["p_home"] >= kp["p_away"]
        fav = g["home"] if fav_home else g["away"]
        return "The model and DraftKings are within a point of each other: about %d%% for %s to win." % (
            pct(kp["p_home"] if fav_home else kp["p_away"]), fav)
    home = gap > 0
    team = g["home"] if home else g["away"]
    m_p = pct(mp["p_home"] if home else mp["p_away"])
    k_p = pct(kp["p_home"] if home else kp["p_away"])
    price = g["odds"]["ml_home"] if home else g["odds"]["ml_away"]
    pts = m_p - k_p
    return ("The model gives %s %d%% to win; DraftKings' %s works out to %d%% without the book's margin, "
            "so the model is %d point%s higher on %s.") % (team, m_p, am(price), k_p, pts, "" if pts == 1 else "s", team)


def pick_text(g: Dict[str, Any], logged: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    """What the desk itself published on this game (a forward-test pick or an info-only lean), plainly.
    When The Board logged the pick on an earlier run at another price, both prices are named."""
    p = g.get("pick")
    if not p or not p.get("team"):
        return None
    mk = KIND_OF_MARKET.get(p.get("market"), str(p.get("market") or "").lower())
    price = am(p.get("book_american"))
    was = [r for r in (logged or []) if r.get("team") == p.get("team") and r.get("market") == p.get("market")
           and r.get("book_american") is not None and r.get("book_american") != p.get("book_american")]
    if was and p.get("kind") != "lean":
        price = "%s now (logged on The Board at %s)" % (price, am(was[0].get("book_american")))
    if p.get("kind") == "lean":
        return "Model lean, shown for information only: %s %s at %s. Not a pick and not counted in any record." % (
            p["team"], mk, price)
    grade = g.get("grade") or p.get("grade")
    return ("Desk forward-test pick%s: %s %s at %s, graded at a DraftKings price as a paper test. "
            "The edge is not proven.") % ((" (Grade %s)" % grade) if grade else "", p["team"], mk, price)


def lineup_text(g: Dict[str, Any]) -> Optional[str]:
    lu = g.get("lineup") or {}
    parts = []
    for side in ("away", "home"):
        t = (lu.get(side) or {}).get("text")
        if t and lu.get("kind") == "injuries" and str(t).startswith("Injury list: "):
            t = str(t)[len("Injury list: "):]
        if t:
            parts.append("%s: %s" % (g[side], t))
    if not parts:
        return None
    return "%s — %s" % (LINEUP_WORD.get(lu.get("kind"), "Lineups"), " · ".join(parts))


def ledger_facts(ledger: Optional[Dict[str, Any]], day: str) -> Dict[str, Any]:
    """Dates and counts only, from the pick ledger: the span behind each label, the other NBA picks
    (player props, team totals) the site logged on the latest NBA date up to today, counting only markets
    the tracker still logs, and the last date an NBA team pick was logged."""
    rows = [p for p in ((ledger or {}).get("picks") or []) if not p.get("voided")]
    done = ("won", "lost", "push")
    out: Dict[str, Any] = {}
    nba_ml = [p for p in rows if p.get("sport") == "NBA" and str(p.get("market") or "").upper().startswith("ML_")]
    if nba_ml:
        ds = sorted(str(p.get("date"))[:10] for p in nba_ml)
        out["nba_ml"] = {"first": ds[0], "last": ds[-1], "sources": sorted({p.get("source") for p in nba_ml})}
    other = [p for p in rows if p.get("sport") == "NBA" and not str(p.get("market") or "").upper().startswith("ML_")
             and not _is_dropped_market(p) and str(p.get("date"))[:10] <= day]
    if other:
        last = max(str(p.get("date"))[:10] for p in other)
        on = [p for p in other if str(p.get("date"))[:10] == last]
        tt = [p for p in on if is_nba_team_market(p.get("market"))]
        out["nba_other"] = {"date": last, "n": len(on), "team_totals": len(tt), "props": len(on) - len(tt),
                            "n_book_priced": sum(1 for p in on if p.get("book_american") is not None)}
    props = [str(p.get("date"))[:10] for p in rows if p.get("sport") == "NBA"
             and not str(p.get("market") or "").upper().startswith("ML_") and not is_nba_team_market(p.get("market"))
             and str(p.get("date"))[:10] <= day]
    if props:
        out["nba_prop_last"] = max(props)
    team = [str(p.get("date"))[:10] for p in rows if p.get("sport") == "NBA" and is_nba_team_market(p.get("market"))
            and str(p.get("date"))[:10] <= day]
    if team:
        out["nba_team_last"] = max(team)
    nfl = [p for p in rows if p.get("source") == "nfl_game_ml"]
    if nfl:
        st = [p for p in nfl if p.get("settled") and p.get("result") in done]
        out["nfl_desk"] = {"first": min(str(p.get("date"))[:10] for p in nfl),
                           "last_settled": max((str(p.get("date"))[:10] for p in st), default=None),
                           "pushes": sum(1 for p in st if p.get("result") == "push")}
    return out


def open_index(board: Optional[Dict[str, Any]]) -> Dict[tuple, List[Dict[str, Any]]]:
    """Board bets already logged and not yet graded, by (sport, matchup, date). A desk pick logged on an
    earlier run stays open in the record even when today's price no longer puts it on the board."""
    idx: Dict[tuple, List[Dict[str, Any]]] = {}
    for r in (((board or {}).get("results") or {}).get("open") or []):
        idx.setdefault((r.get("sport"), r.get("matchup"), str(r.get("date") or "")[:10]), []).append(r)
    return idx


def logged_text(g: Dict[str, Any], rows: List[Dict[str, Any]]) -> Optional[str]:
    """No pick on the board now, but the desk logged one (or both sides) on an earlier run: say so."""
    if not rows or (g.get("pick") or {}).get("team"):
        return None
    bits = ["%s moneyline at %s" % (r.get("team"), am(r.get("book_american"))) for r in rows]
    both = len({r.get("team") for r in rows}) > 1
    return ("Logged earlier as a desk forward-test pick%s, still open (paper test, edge not proven): %s. "
            "Not on the board now." % (" on both sides (each scored on its own)" if both else "",
                                       " and ".join(bits)))


def no_pick_text(g: Dict[str, Any], logged: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
    """Said on the card itself when the desk published nothing on this game and logged nothing on it."""
    if (g.get("pick") or {}).get("team") or logged:
        return None
    sport = g.get("sport")
    if str(g.get("desk_verdict") or "").upper() == "NO EDGE":
        return ("The %s made no pick on this game: its verdict is no edge (on this season's games its model "
                "adds nothing to DraftKings' price)." % SPORT_DESK.get(sport, "desk"))
    return "The %s made no pick and no lean on this game." % SPORT_DESK.get(sport, "desk")


def nba_other_text(facts: Dict[str, Any], status: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The site's OTHER NBA picks (not the game desk's): still logged daily from the prop modules. Whether
    team totals are among them comes from the tracker's stop list (status), never from fixed wording."""
    o = facts.get("nba_other")
    st = status if status is not None else (facts.get("nba_team_status") or nba_team_status())
    stopped = ""
    if not st["team_totals_logged"]:
        last = facts.get("nba_team_last")
        stopped = (" NBA team totals are no longer logged%s; past ones keep "
                   "their grades." % ((" (last one on %s)" % short_day(last)) if last else ""))
    props_stopped = ""
    if _is_dropped_market({"sport": "NBA", "market": "PRA_UNDER_30.5"}):
        plast = facts.get("nba_prop_last")
        props_stopped = (" NBA player props are no longer logged%s; past ones keep their grades." % (
            (" (last one on %s)" % short_day(plast)) if plast else ""))
    if stopped and props_stopped and facts.get("nba_team_last") and facts.get("nba_team_last") == facts.get("nba_prop_last"):
        stopped, props_stopped = (" NBA team totals and player props are no longer logged (last ones on %s); past "
                                  "ones keep their grades." % short_day(facts["nba_team_last"])), ""
    if not o:
        stops = stopped + props_stopped
        return {"text": "Other NBA picks are separate from the game desk." + stops + " Listed on:",
                "links": [{"href": "nba.html", "label": "NBA page"}]} if stops else None
    priced = ("graded at the model's own price, since no sportsbook price is stored for them" if not o["n_book_priced"]
              else "%d of %d graded at a real sportsbook price" % (o["n_book_priced"], o["n"]))
    if st["team_totals_logged"]:
        proj = (" New team totals come from the team-by-team projections." if st.get("on_projections") else "")
        text = ("Other NBA picks are separate from the game desk and still logged: player props and team "
                "totals (%d on %s: %d props, %d team totals), %s.%s Listed on:" % (
                    o["n"], short_day(o["date"]), o["props"], o["team_totals"], priced, proj))
    else:
        text = ("Other NBA picks are separate from the game desk and still logged: player props (%d on %s), %s.%s "
                "Listed on:" % (o["props"], short_day(o["date"]), priced, stopped))
    return {"text": text,
            "links": [{"href": "nba.html", "label": "NBA page"}, {"href": "real-prices.html", "label": "Real prices"}]}


# ---------------------------------------------------------------- labels
def wl_index(wl: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    idx: Dict[str, Dict[str, Any]] = {}
    for d in (wl or {}).get("desks") or []:
        for dim in d.get("dimensions") or []:
            for r in dim.get("rows") or []:
                if r.get("id"):
                    idx[r["id"]] = r
    return idx


def nfl_board_line(board: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The NFL line of The Board's graded record (Track record shows the same numbers)."""
    r = (((board or {}).get("results") or {}).get("by_sport") or {}).get("NFL")
    if not r or r.get("wins") is None:
        return None
    return r


def nfl_record(desk: Optional[Dict[str, Any]], board: Optional[Dict[str, Any]] = None,
               facts: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """The NFL desk's own record: its forward test (every logged NFL desk moneyline pick, at the logged
    DraftKings price), as the desk card on the NFL page publishes it. The Board's NFL line rides along."""
    f = ((((desk or {}).get("sports") or {}).get("nfl") or {}).get("forward_test")) or {}
    if f.get("settled_w") is None or f.get("settled_l") is None:
        return None
    nf = (facts or {}).get("nfl_desk") or {}
    return {"wins": f["settled_w"], "losses": f["settled_l"], "units": f.get("units"), "n_logged": f.get("n_logged"),
            "pushes": nf.get("pushes"), "first": nf.get("first"), "last_settled": nf.get("last_settled"),
            "open": (f.get("open") or {}).get("n"), "beat_close_pct": f.get("beat_close_pct"), "n_clv": f.get("n_clv"),
            "board": nfl_board_line(board)}


def label_for(sport: str, kind: str, idx: Dict[str, Dict[str, Any]], nfl: Optional[Dict[str, Any]],
              data_through: Optional[str], facts: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    facts = facts or {}
    if sport == "NFL":
        if not nfl:
            return None
        w, l_ = nfl["wins"], nfl["losses"]
        sp = span(nfl.get("first"), nfl.get("last_settled"))
        b = nfl.get("board") or {}
        n_set = w + l_ + (nfl.get("pushes") or 0)
        board_line = (" The Board's NFL line on Track record is narrower: only the desk picks that were on The Board "
                      "(since Nov 15, grades A/B) at the board's game-day price, %d-%d (%s%.2fu)." % (
                          b["wins"], b["losses"], "+" if (b.get("net_units") or 0) > 0 else "−",
                          abs(b.get("net_units") or 0))) if b.get("wins") is not None else ""
        return {"code": "paper", "tag": "NFL desk paper test%s: %d-%d" % ((", " + sp) if sp else "", w, l_),
                "lead": "So far:",
                "source": ("NFL desk forward test, as its card on the NFL page shows: every NFL desk moneyline pick "
                           "logged%s, graded at the DraftKings price it was logged at%s" % (
                               (" since " + short_day(nfl["first"])) if nfl.get("first") else "",
                               (", settled through " + short_day(nfl["last_settled"])) if nfl.get("last_settled") else "")),
                "record": {"wins": w, "losses": l_, "pushes": nfl.get("pushes"), "units": nfl.get("units"),
                           "n": n_set, "n_logged": nfl.get("n_logged"), "open": nfl.get("open"),
                           "beat_close_pct": nfl.get("beat_close_pct"), "n_clv": nfl.get("n_clv"),
                           "roi_pct": round(nfl["units"] / (w + l_) * 100, 1) if nfl.get("units") is not None and (w + l_) else None},
                "sentence": ("Paper test, no edge proven." + board_line +
                             " Where it wins and loses covers NHL and NBA only, so no label is made up for NFL.")}
    rid = WL_ROW.get((sport, kind))
    r = idx.get(rid) if rid else None
    if not r:
        return None
    code = r.get("verdict") or "too_few"
    n, nb = r.get("n") or 0, r.get("n_book_priced") or 0
    if n and nb >= n:
        priced = "All %d graded at a real DraftKings price." % n
    elif nb:
        priced = "%d of %d graded at a real DraftKings price; the rest at the model's own price." % (nb, n)
    else:
        priced = "Graded at the model's own price (no sportsbook price stored), so units measure calibration."
    lead = "%s %s so far:" % (sport, KIND_WORD.get(kind, kind))
    nm = facts.get("nba_ml") if sport == "NBA" else None
    if nm:   # the NBA game desk stopped making picks: say these are the earlier ones, and when
        lead = "Earlier NBA moneyline picks and leans (%s, none since):" % span(nm["first"], nm["last"])
    return {"code": code, "tag": VERDICT_TAG.get(code, code),
            "lead": lead,
            "source": "Where it wins and loses (%s, data through %s)" % (r.get("label") or kind, data_through or "—"),
            "record": {"wins": r.get("wins"), "losses": r.get("losses"), "units": r.get("units"), "n": n,
                       "roi_pct": r.get("roi_pct"), "hit_pct": r.get("hit_pct_pred_rows", r.get("hit_pct")),
                       "model_pct": r.get("avg_pred_pct"), "gap_pts": r.get("calibration_gap_pts"),
                       "n_book_priced": nb},
            "priced": priced, "sentence": r.get("sentence")}


# ---------------------------------------------------------------- build
def build_card(g: Dict[str, Any], idx, nfl, data_through, now: dt.datetime,
               facts: Optional[Dict[str, Any]] = None, opened: Optional[Dict[tuple, Any]] = None) -> Dict[str, Any]:
    facts = facts or {}
    matchup = g.get("matchup") or "%s @ %s" % (g["away"], g["home"])
    logged = (opened or {}).get((g.get("sport"), matchup, str(g.get("date") or et_date(g.get("start")) or "")[:10])) or []
    p = g.get("pick") or {}
    kind = KIND_OF_MARKET.get(p.get("market"), "moneyline")
    mp, kp = model_probs(g), market_probs(g)
    start = parse_utc(g.get("start"))
    return {
        "id": g.get("id"), "sport": g.get("sport"), "matchup": g.get("matchup") or "%s @ %s" % (g["away"], g["home"]),
        "away": g["away"], "home": g["home"],
        "start_utc": start.strftime("%Y-%m-%dT%H:%M:%SZ") if start else None,
        "start_pt": pt_time(g.get("start")) or "time TBD",
        "started": bool(start and start <= now),
        "model": {"p_home": round(mp["p_home"], 4), "p_away": round(mp["p_away"], 4)} if mp else None,
        "model_text": model_text(g, mp),
        "desk_verdict": g.get("desk_verdict"),
        "desk_note": DESK_NOTE.get(str(g.get("desk_verdict") or "").upper()),
        "line": line_text(g),
        "line_note": None if has_line(g) else "No real line stored",
        "market": {"p_home": round(kp["p_home"], 4), "p_away": round(kp["p_away"], 4)} if kp and has_line(g) else None,
        "diff": diff_sentence(g),
        "pick": pick_text(g, logged),
        "logged": logged_text(g, logged),
        "no_pick": no_pick_text(g, logged),
        "other_picks": nba_other_text(facts) if g.get("sport") == "NBA" else None,
        "lineup": lineup_text(g),
        "kind": kind,
        "label": label_for(g.get("sport"), kind, idx, nfl, data_through, facts),
    }


def build(board: Dict[str, Any], wl: Optional[Dict[str, Any]] = None, desk: Optional[Dict[str, Any]] = None,
          now: Optional[dt.datetime] = None, ledger: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    games = [g for g in (board or {}).get("games") or [] if g.get("sport") in SPORTS]
    day = (board or {}).get("date_et") or (et_date(now.isoformat()) if ET else now.strftime("%Y-%m-%d"))
    facts, opened = ledger_facts(ledger, day), open_index(board)
    facts["nba_team_status"] = nba_team_status()
    idx, nfl = wl_index(wl), nfl_record(desk, board, facts)
    data_through = (wl or {}).get("data_through")

    def gday(g):
        return g.get("date") or et_date(g.get("start"))

    cards, sports = [], []
    for s in SPORTS:
        todays = sorted((g for g in games if g.get("sport") == s and gday(g) == day),
                        key=lambda g: (g.get("start") or "", g.get("matchup") or ""))
        later = sorted({gday(g) for g in games if g.get("sport") == s and (gday(g) or "") > day})
        sd = ((desk or {}).get("sports") or {}).get(s.lower()) or {}
        verdict = str(sd.get("verdict") or "").split(":")[0].strip() or None
        sports.append({
            "sport": s, "n": len(todays),
            "note": None if todays else "No %s games on %s (US Eastern date)%s." % (
                s, day_label(day), (" · next listed: %s" % day_label(later[0])) if later else ""),
            "model_version": sd.get("model_version"), "verdict": verdict,
        })
        cards += [build_card(g, idx, nfl, data_through, now, facts, opened) for g in todays]
    cards.sort(key=lambda c: (c["start_utc"] or "9", SPORTS.index(c["sport"]), c["matchup"]))
    return {
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "day_et": day, "day_label": day_label(day),
        "day_rule": "Today = the US Eastern calendar date (the date the board and the leagues use). Start times are Pacific.",
        "banner": BANNER,
        "price_note": ("Records are graded at the real DraftKings price where one was stored, otherwise at the "
                       "model's own price (that measures calibration, not betting skill). The win chances are the "
                       "desk model's; DraftKings' are its moneyline with the book's margin taken out."),
        "board_generated_at": (board or {}).get("generated_at"),
        "odds_observed_at": (board or {}).get("odds_observed_at"),
        "book": (board or {}).get("book"),
        "wins_losses_through": data_through,
        "sports": sports, "cards": cards, "n_cards": len(cards),
        "nba_team_picks": facts["nba_team_status"],
        "sources": {
            "games, start times, model win chances, DraftKings line, desk pick / lean, lineup line": "data/board.json",
            "labels (NHL, NBA)": "data/wins_losses.json",
            "label (NFL)": "data/game_lines_desk.json sports.nfl.forward_test (the NFL page's desk card); "
                           "The Board's NFL line from data/board.json results.by_sport.NFL (Track record)",
            "desk model version / verdict": "data/game_lines_desk.json",
            "record spans, other NBA picks": "data/all_picks_ledger.json (dates and counts only)",
            "which NBA team picks are still logged": "all_picks_tracker stop list (NBA_DROPPED_MARKETS); "
                                                     "nba_team_total_props.PROJECTION_SOURCE",
        },
        "note": "Analysis only: EdgeStat never places bets. Informational only, 21+.",
    }


def _load(name: str) -> Optional[Dict[str, Any]]:
    try:
        with open(os.path.join(DATA_DIR, name), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def main(argv=None) -> int:
    board = _load("board.json") or {}
    out = build(board, _load("wins_losses.json"), _load("game_lines_desk.json"), ledger=_load("all_picks_ledger.json"))
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    os.replace(tmp, OUT)
    print("tonight_minute: %s · %s" % (out["day_et"], " · ".join("%s %d" % (s["sport"], s["n"]) for s in out["sports"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
