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
  data/game_lines_desk.json  model version + verdict per desk (header only)
No game is called a good bet; no stake is suggested. NFL is read-only here: nothing about the NFL desk's
picks or rules is touched, and its label is The Board's own NFL record (wins_losses covers NHL/NBA only).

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
    "NO EDGE": ("Desk verdict: no edge. On this season's games the model adds nothing to DraftKings' price, "
                "so the desk makes no picks; the win chance shown is the raw model's."),
}
LINEUP_WORD = {"goalies": "Goalies", "qbs": "QBs", "injuries": "Injuries"}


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


def pick_text(g: Dict[str, Any]) -> Optional[str]:
    """What the desk itself published on this game (a forward-test pick or an info-only lean), plainly."""
    p = g.get("pick")
    if not p or not p.get("team"):
        return None
    mk = KIND_OF_MARKET.get(p.get("market"), str(p.get("market") or "").lower())
    price = am(p.get("book_american"))
    if p.get("kind") == "lean":
        return "Model lean, shown for information only: %s %s at %s. Not a pick and not counted in any record." % (
            p["team"], mk, price)
    grade = g.get("grade") or p.get("grade")
    return ("Desk forward-test pick: %s %s at %s%s, logged at the DraftKings price as a paper test. "
            "The edge is not proven.") % (p["team"], mk, price, (" (Grade %s)" % grade) if grade else "")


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


# ---------------------------------------------------------------- labels
def wl_index(wl: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    idx: Dict[str, Dict[str, Any]] = {}
    for d in (wl or {}).get("desks") or []:
        for dim in d.get("dimensions") or []:
            for r in dim.get("rows") or []:
                if r.get("id"):
                    idx[r["id"]] = r
    return idx


def nfl_record(board: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The NFL line of The Board's graded record (Track record shows the same numbers)."""
    r = (((board or {}).get("results") or {}).get("by_sport") or {}).get("NFL")
    if not r or r.get("wins") is None:
        return None
    return r


def label_for(sport: str, kind: str, idx: Dict[str, Dict[str, Any]], nfl: Optional[Dict[str, Any]],
              data_through: Optional[str]) -> Optional[Dict[str, Any]]:
    if sport == "NFL":
        if not nfl:
            return None
        return {"code": "paper", "tag": "NFL desk: paper test, %d-%d" % (nfl["wins"], nfl["losses"]),
                "lead": "So far:",
                "source": "Track record (The Board's graded NFL bets, each at the DraftKings price it was logged at)",
                "record": {"wins": nfl["wins"], "losses": nfl["losses"], "units": nfl.get("net_units"),
                           "roi_pct": nfl.get("roi_pct"), "n": nfl.get("n_settled"), "open": nfl.get("n_pending"),
                           "beat_close_pct": nfl.get("beat_close_pct"), "n_clv": nfl.get("n_clv")},
                "sentence": "Paper test, no edge proven. Where it wins and loses covers NHL and NBA only, "
                            "so no label is made up for NFL."}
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
    return {"code": code, "tag": VERDICT_TAG.get(code, code),
            "lead": "%s %s so far:" % (sport, KIND_WORD.get(kind, kind)),
            "source": "Where it wins and loses (%s, data through %s)" % (r.get("label") or kind, data_through or "—"),
            "record": {"wins": r.get("wins"), "losses": r.get("losses"), "units": r.get("units"), "n": n,
                       "roi_pct": r.get("roi_pct"), "hit_pct": r.get("hit_pct_pred_rows", r.get("hit_pct")),
                       "model_pct": r.get("avg_pred_pct"), "gap_pts": r.get("calibration_gap_pts"),
                       "n_book_priced": nb},
            "priced": priced, "sentence": r.get("sentence")}


# ---------------------------------------------------------------- build
def build_card(g: Dict[str, Any], idx, nfl, data_through, now: dt.datetime) -> Dict[str, Any]:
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
        "pick": pick_text(g),
        "lineup": lineup_text(g),
        "kind": kind,
        "label": label_for(g.get("sport"), kind, idx, nfl, data_through),
    }


def build(board: Dict[str, Any], wl: Optional[Dict[str, Any]] = None, desk: Optional[Dict[str, Any]] = None,
          now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    games = [g for g in (board or {}).get("games") or [] if g.get("sport") in SPORTS]
    day = (board or {}).get("date_et") or (et_date(now.isoformat()) if ET else now.strftime("%Y-%m-%d"))
    idx, nfl = wl_index(wl), nfl_record(board)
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
        cards += [build_card(g, idx, nfl, data_through, now) for g in todays]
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
        "sources": {
            "games, start times, model win chances, DraftKings line, desk pick / lean, lineup line": "data/board.json",
            "labels (NHL, NBA)": "data/wins_losses.json",
            "label (NFL)": "data/board.json results.by_sport.NFL (the Track record numbers)",
            "desk model version / verdict": "data/game_lines_desk.json",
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
    out = build(board, _load("wins_losses.json"), _load("game_lines_desk.json"))
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    os.replace(tmp, OUT)
    print("tonight_minute: %s · %s" % (out["day_et"], " · ".join("%s %d" % (s["sport"], s["n"]) for s in out["sports"])))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
