"""
EdgeStat -- NFL + NHL game-lines desk (moneylines vs the DraftKings price).

WHY (2026-10-28): the NFL and NHL "game models" were record-based Elo with no
margin of victory, and NHL's added a flat +10pp home "calibration shift" fitted
on 93 games (Brier 0.313 -- worse than a coin). No NFL/NHL pick had ever been
priced at a real book line; the props desks pay themselves at their own fair
odds. This desk does it the MLB way:

  1. RATINGS -- margin-of-victory Elo over every regular-season + playoff final
     (data/game_finals_<sport>.json seed, last season onward, merged daily with
     the rolling finals files). Season carry-over regresses 1/3 to the mean.
  2. MARKET -- DraftKings' no-vig probability from the live board
     (espn_odds.json); data/dk_lines_<sport>.json keeps every game's open and
     close so the desk can be judged against the market.
  3. BLEND -- logit(p) = logit(p_dk) + w * (logit(p_elo) - logit(p_dk)). w is
     FITTED walk-forward on this season's DK-priced games (minimum log loss); a
     model that adds nothing gets w = 0 and therefore makes no picks.
  4. PICKS -- a moneyline only when p * decimal(DK price) - 1 >= MIN_EDGE, at the
     DK price, graded by the ledger on the final score. Never curated by
     default: the backtest has to earn that (see `verdict`).

Output: data/game_lines_desk.json (board + backtest), dk_lines_* (grown),
game_finals_* (grown).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
from typing import Any, Dict, List, Optional, Tuple

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
OUT = os.path.join(DATA_DIR, "game_lines_desk.json")

# Elo parameters per sport. NFL: 538-style (K 20, HFA ~48 Elo, log-MOV
# multiplier with autocorrelation correction). NHL: K 8, HFA ~25 Elo, MOV
# multiplier from 538's hockey model; OT/SO wins count as a one-goal margin.
PARAMS = {
    "nfl": {"k": 20.0, "hfa": 48.0, "carry": 1 / 3},
    "nhl": {"k": 8.0, "hfa": 25.0, "carry": 1 / 3},
    # NBA (2026-11-03): 538's NBA Elo -- K 20, HFA ~100 Elo, carry-over 1/4,
    # MOV multiplier ((MOV+3)^0.8) / (7.5 + 0.006 * winner's Elo edge).
    "nba": {"k": 20.0, "hfa": 100.0, "carry": 0.25},
    # NCAAB (2026-11-13): margin Elo with the NBA multiplier; college rosters churn, so a
    # heavier pull to the mean between seasons. K / HFA re-fitted on last season (fit_params).
    "ncaab": {"k": 25.0, "hfa": 80.0, "carry": 0.5},
}
# (2026-11-13) Research-only desks: a model side and a backtest for the board's information,
# but NO picks and NO leans until Brandon promotes the sport -- the college basketball desk
# has no DraftKings price history yet to be judged against (it starts accruing 11/13).
RESEARCH_ONLY = {"ncaab"}
MIN_EDGE = 0.04          # 4% expected value at the DK price
W_GRID = [i / 20 for i in range(21)]
MIN_BACKTEST_N = 60      # below this, w stays 0 (not enough evidence to lean on)
# Stamped on every logged pick (ledger `desk_model`) so the forward test can
# score each model version on its own picks. Picks logged before a version
# existed carry none -> "v1".
MODEL_VERSION = {"nfl": "v2-qb (2026-10-29)", "nhl": "v3-xg-gsax-rest (2026-12-15)",
                 "nba": "v3-lineup-rest (2026-12-15)", "ncaab": "v1-elo (2026-11-13, research only)"}


def _load(p: str) -> Dict[str, Any]:
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _dump(p: str, o: Any) -> None:
    with open(p, "w", encoding="utf-8") as f:
        json.dump(o, f, indent=0)


def _dec(a) -> Optional[float]:
    try:
        a = float(a)
    except (TypeError, ValueError):
        return None
    if a == 0:
        return None
    return 1 + a / 100 if a > 0 else 1 + 100 / abs(a)


def _american(p: float) -> Optional[int]:
    if p is None or not 0.01 < p < 0.99:
        return None
    return -int(round(100 * p / (1 - p))) if p >= 0.5 else int(round(100 * (1 - p) / p))


def _no_vig(ml_home, ml_away) -> Optional[float]:
    dh, da = _dec(ml_home), _dec(ml_away)
    if not dh or not da:
        return None
    ih, ia = 1 / dh, 1 / da
    return ih / (ih + ia)


def _logit(p: float) -> float:
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def _sig(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def _odds_games(odds: Dict[str, Any]) -> List[Dict[str, Any]]:
    """(2026-11-13) Today's ESPN games plus the night-before slate (espn_odds.games_next_day),
    deduped by event id. The desk is the only reader of games_next_day besides the board, so
    tomorrow's NBA / NHL lines enter the line history at their true open."""
    out, seen = [], set()
    for g in list(odds.get("games") or []) + list(odds.get("games_next_day") or []):
        k = str(g.get("event_id") or "")
        if k and k in seen:
            continue
        seen.add(k)
        out.append(g)
    return out


def _et_day(ct: dt.datetime) -> str:
    """(2026-11-13 review) The Eastern calendar date of a UTC start, by the real zone. A fixed
    -4h is right only in summer: from November a 11 PM ET start landed on the next day."""
    try:
        from zoneinfo import ZoneInfo
        return ct.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    except Exception:
        return (ct - dt.timedelta(hours=5 if ct.month in (11, 12, 1, 2) else 4)).date().isoformat()


def _season_key(sport: str, date: str) -> int:
    """NFL season starts in September; NHL in October. Anything before the
    season-start month belongs to the previous season."""
    y, m = int(date[:4]), int(date[5:7])
    start = 8 if sport == "nfl" else 9      # NHL + NBA open in October
    return y if m >= start else y - 1


# ---------------------------------------------------------------- finals ----
_ABBR_ALIAS = {"nhl": {"UTAH": "UTA", "LA": "LA", "SJ": "SJ", "TB": "TB", "NJ": "NJ"},
               "nfl": {"WSH": "WSH", "LAR": "LAR", "JAX": "JAX"}}


def _norm_team(sport: str, t: Optional[str]) -> str:
    t = str(t or "").upper().strip()
    return _ABBR_ALIAS.get(sport, {}).get(t, t)


def _grow_finals_espn(sport: str, days: int = 3) -> int:
    """(2026-11-13) Sports with no rolling *_historical.json feed (college basketball): merge the
    last few days' ESPN finals into the seed file. Network fail-soft (a failed call adds nothing)."""
    if sport != "ncaab":
        return 0
    import sys as _sys
    _sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
    try:
        import build_game_finals_seed as seedmod
    except Exception:
        return 0
    p = os.path.join(DATA_DIR, f"game_finals_{sport}.json")
    doc = _load(p)
    have = {g["id"]: g for g in (doc.get("games") or []) if g.get("id")}
    n0 = len(have)
    path, _ = seedmod.SPORTS[sport]
    for i in range(1, days + 1):
        day = dt.date.today() - dt.timedelta(days=i)
        sb = seedmod._get(f"{seedmod.BASE}/{path}/scoreboard?dates={day:%Y%m%d}" + seedmod.QUERY.get(sport, "&limit=100"))
        for ev in (sb or {}).get("events") or []:
            g = seedmod._final(ev, day.isoformat())
            if g:
                have[g["id"]] = g
    if len(have) > n0:
        games = sorted(have.values(), key=lambda g: (g["date"], g["id"]))
        _dump(p, dict(doc, generated_at=dt.datetime.now().isoformat(timespec="seconds"), n_games=len(games), games=games))
    return len(have) - n0


def load_finals(sport: str) -> List[Dict[str, Any]]:
    """Seed finals + the rolling daily finals file, deduped by (date, away, home)."""
    _grow_finals_espn(sport)
    seed = _load(os.path.join(DATA_DIR, f"game_finals_{sport}.json")).get("games") or []
    by: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    for g in seed:
        k = (g["date"], _norm_team(sport, g["away"]), _norm_team(sport, g["home"]))
        by[k] = dict(g, home=k[2], away=k[1])
    roll = _load(os.path.join(DATA_DIR, f"{sport}_historical.json")).get("games") or []
    added = 0
    for g in roll:
        if g.get("home_score") is None or g.get("away_score") is None:
            continue
        d = str(g.get("date") or "")[:10]
        k = (d, _norm_team(sport, g.get("away_abbrev")), _norm_team(sport, g.get("home_abbrev")))
        if not all(k) or k in by:
            continue
        hp, ap = g.get("home_periods") or [], g.get("away_periods") or []
        by[k] = {"id": None, "date": d, "season": None, "season_type": 2, "neutral": False,
                 "home": k[2], "away": k[1], "home_score": int(g["home_score"]),
                 "away_score": int(g["away_score"]),
                 "ot": max(len(hp), len(ap)) > (3 if sport == "nhl" else 4)}
        added += 1
    games = sorted(by.values(), key=lambda g: (g["date"], g["home"]))
    if added:
        _dump(os.path.join(DATA_DIR, f"game_finals_{sport}.json"),
              {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "sport": sport,
               "source": "ESPN finals (seed + daily rolling merge)", "n_games": len(games), "games": games})
    return games


# ------------------------------------------------------------------- elo ----
class Elo:
    def __init__(self, sport: str, k: float, hfa: float, carry: float):
        self.sport, self.k, self.hfa, self.carry = sport, k, hfa, carry
        self.r: Dict[str, float] = {}
        self.season: Optional[int] = None

    def _rating(self, t: str) -> float:
        return self.r.get(t, 1500.0)

    def p_home(self, home: str, away: str, neutral: bool = False) -> float:
        diff = self._rating(home) - self._rating(away) + (0 if neutral else self.hfa)
        return 1 / (1 + 10 ** (-diff / 400))

    def new_season(self, s: int) -> None:
        if self.season is not None and s != self.season:
            self.r = {t: 1500 + (v - 1500) * (1 - self.carry) for t, v in self.r.items()}
        self.season = s

    def update(self, g: Dict[str, Any]) -> None:
        h, a = g["home"], g["away"]
        hs, as_ = g["home_score"], g["away_score"]
        if hs == as_:
            res, mov = 0.5, 0
        else:
            res = 1.0 if hs > as_ else 0.0
            mov = 1 if g.get("ot") else abs(hs - as_)
        p = self.p_home(h, a, g.get("neutral"))
        diff_w = (self._rating(h) - self._rating(a) + (0 if g.get("neutral") else self.hfa)) * (1 if res == 1 else -1)
        if self.sport == "nfl":
            mult = math.log(mov + 1) * (2.2 / (diff_w * 0.001 + 2.2)) if mov else 1.0
        elif self.sport in ("nba", "ncaab"):
            mult = ((mov + 3) ** 0.8) / (7.5 + 0.006 * diff_w) if mov else 1.0
        else:
            mult = (0.6686 * math.log(mov) + 0.8048) if mov >= 1 else 1.0
        delta = self.k * mult * (res - p)
        self.r[h] = self._rating(h) + delta
        self.r[a] = self._rating(a) - delta


def replay(sport: str, finals: List[Dict[str, Any]], params: Dict[str, float],
           stop_before: Optional[str] = None) -> Elo:
    e = Elo(sport, params["k"], params["hfa"], params["carry"])
    for g in finals:
        if stop_before and g["date"] >= stop_before:
            break
        e.new_season(_season_key(sport, g["date"]))
        e.update(g)
    return e


def pregame_elo(sport: str, finals: List[Dict[str, Any]], params: Dict[str, float]) -> Dict[Tuple[str, str, str], float]:
    """Walk-forward pre-game Elo home probability for every final (each game
    rated only on the games before its date)."""
    e = Elo(sport, params["k"], params["hfa"], params["carry"])
    out, i = {}, 0
    for g in finals:
        while i < len(finals) and finals[i]["date"] < g["date"]:
            e.new_season(_season_key(sport, finals[i]["date"]))
            e.update(finals[i])
            i += 1
        e.new_season(_season_key(sport, g["date"]))
        out[(g["date"], g["away"], g["home"])] = e.p_home(g["home"], g["away"], g.get("neutral"))
    return out


# ----------------------------------------------------------- NHL goalies ----
def nhl_goalie_model(finals: List[Dict[str, Any]], params: Dict[str, float], season_start: str) -> Dict[str, Any]:
    """The NHL model beyond Elo (2026-10-28): one logistic regression on
    [logit(walk-forward Elo), shot differential, goalie edge, rest, 1], fitted
    on LAST season only, so this season stays a clean test against DraftKings.
    Two variants: `proj` uses the projected starter (what the pipeline knows
    when it bets), `known` the actual starter (a ceiling -- the DK close
    already knows who starts). Returns per-game logit adjustments over Elo for
    the backtest plus the state for today's board."""
    import nhl_goalies as ng
    import nhl_xg as nx
    grown = ng.grow()
    xg_grown = nx.grow()
    games = ng.ordered_games()
    feats, state = ng.history_features(games)
    # v3 (2026-12-15, docs/NHL-XG-STUDY.md): shot quality. Team xG form replaces the raw
    # shots-on-goal EWMA and goalie GSAx (vs expected goals) replaces GSAA (vs save %).
    xg_rows = nx.ordered()
    xfeats, xstate, _ = nx.history_features(xg_rows, games)
    zero = {"xg": 0.0, "xg5": 0.0, "gsax_proj": 0.0, "gsax_known": 0.0, "has_xg": 0}
    for k, f in feats.items():
        f.update(xfeats.get(k, zero))
    state.xg = xstate
    pre = pregame_elo("nhl", finals, params)
    last_start = f"{int(season_start[:4]) - 1}-11-01"   # skip October: goalie/usage state still thin
    cols = {"proj": "goalie_proj", "known": "goalie_known"}

    def x_of(L, f, v):
        return [L, f["xg"], f[f"gsax_{v}"], f["rest"], 1.0]

    rows = {v: [] for v in cols}
    for g in finals:
        k = (g["date"], g["away"], g["home"])
        if not (last_start <= g["date"] < season_start) or k not in feats or g["home_score"] == g["away_score"]:
            continue
        y = 1.0 if g["home_score"] > g["away_score"] else 0.0
        for v in cols:
            rows[v].append((0.0, x_of(_logit(pre[k]), feats[k], v), y))
    betas = {v: ng.fit_logit_offset(r) for v, r in rows.items()}

    def z(v, L, f):
        return sum(b * x for b, x in zip(betas[v], x_of(L, f, v)))

    def make(v):
        return lambda k: (z(v, _logit(pre[k]), feats[k]) - _logit(pre[k])) if k in feats and k in pre and betas[v] else 0.0

    def fit_ll(v):
        r = rows[v]
        base = sum(_ll(_sig(x[0]), y) for _, x, y in r) / len(r)
        model = sum(_ll(_sig(sum(b * xi for b, xi in zip(betas[v], x))), y) for _, x, y in r) / len(r)
        return {"elo": round(base, 4), "model": round(model, 4)}

    return {"betas": {v: [round(x, 4) for x in b] for v, b in betas.items()},
            "fit_n": len(rows["proj"]), "fit_logloss": {v: fit_ll(v) for v in rows},
            "adj": {v: make(v) for v in betas}, "z": z, "state": state, "n_grown": grown,
            "n_goalie_games": len(games), "n_xg_games": len(xg_rows), "n_xg_added_today": xg_grown}


# ------------------------------------------------- NBA availability ----
def nba_avail_model(finals: List[Dict[str, Any]], params: Dict[str, float], season_start: str) -> Dict[str, Any]:
    """The NBA model beyond Elo (2026-11-11): logistic regression on
    [logit(walk-forward Elo), lineup value (home - away), back-to-back
    (away - home), 1], fitted on LAST season only with the players who actually
    appeared. v3 (2026-12-15, docs/NBA-LINEUP-STUDY.md): lineup value (the players
    who take the floor, rated from their own box scores wherever they played)
    replaced v2's abnormal value missing. Live, absences come from ESPN's injury report (nba_avail.project)
    and a game with a material Day-To-Day player is never picked."""
    import nba_avail as na
    import nhl_goalies as _fit   # shared offset-logistic fitter
    grown = na.grow()
    games = na.ordered_games()
    feats, state = na.history_features(games)
    state.names = na.load().get("names") or {}
    pre = pregame_elo("nba", finals, params)
    last_start = f"{int(season_start[:4]) - 1}-11-15"   # skip the first weeks: rosters / minutes still forming
    rows = []
    for g in finals:
        k = (g["date"], g["away"], g["home"])
        if not (last_start <= g["date"] < season_start) or k not in feats or k not in pre or g["home_score"] == g["away_score"]:
            continue
        rows.append((0.0, [_logit(pre[k]), feats[k]["lineup"], feats[k]["rest"], 1.0],
                     1.0 if g["home_score"] > g["away_score"] else 0.0))
    betas = _fit.fit_logit_offset(rows)

    def z(L, lineup, rest):
        return (betas[0] * L + betas[1] * lineup + betas[2] * rest + betas[3]) if betas else L

    def adj(k):
        return (z(_logit(pre[k]), feats[k]["lineup"], feats[k]["rest"]) - _logit(pre[k])) if betas and k in feats and k in pre else 0.0

    fit_ll = None
    if rows:
        fit_ll = {"elo": round(sum(_ll(_sig(x[0]), y) for _, x, y in rows) / len(rows), 4),
                  "model": round(sum(_ll(_sig(z(x[0], x[1], x[2])), y) for _, x, y in rows) / len(rows), 4)}
    return {"betas": [round(b, 4) for b in betas], "fit_n": len(rows), "fit_logloss": fit_ll,
            "adj": adj, "z": z, "state": state, "n_grown": grown, "n_player_games": len(games)}


# ----------------------------------------------------------- NFL QBs ----
def nfl_qb_model(finals: List[Dict[str, Any]], params: Dict[str, float], season_start: str) -> Dict[str, Any]:
    """The NFL model beyond Elo (2026-10-29): logistic regression on
    [logit(walk-forward Elo), QB edge, 1] with the ACTUAL starter, fitted on
    LAST season only. Live, the starter is projected from the last start /
    regular + ESPN's injury report, and a game whose QB situation is
    uncertain is never picked (see nfl_qbs.project)."""
    import nfl_qbs as nq
    grown = nq.grow()
    games = nq.ordered_games()
    feats, state = nq.history_features(games)
    pre = pregame_elo("nfl", finals, params)
    last_start = f"{int(season_start[:4]) - 1}-09-20"   # skip the first two weeks: usage state still empty
    rows = []
    for g in finals:
        k = (g["date"], g["away"], g["home"])
        if not (last_start <= g["date"] < season_start) or k not in feats or k not in pre or g["home_score"] == g["away_score"]:
            continue
        rows.append((0.0, [_logit(pre[k]), feats[k]["qb"], 1.0], 1.0 if g["home_score"] > g["away_score"] else 0.0))
    import nhl_goalies as _fit   # shared offset-logistic fitter
    betas = _fit.fit_logit_offset(rows)

    def z(L, qb):
        return betas[0] * L + betas[1] * qb + betas[2] if betas else L

    def adj(k):
        return (z(_logit(pre[k]), feats[k]["qb"]) - _logit(pre[k])) if betas and k in feats and k in pre else 0.0

    fit_ll = None
    if rows:
        fit_ll = {"elo": round(sum(_ll(_sig(x[0]), y) for _, x, y in rows) / len(rows), 4),
                  "model": round(sum(_ll(_sig(z(x[0], x[1])), y) for _, x, y in rows) / len(rows), 4)}
    return {"betas": [round(b, 4) for b in betas], "fit_n": len(rows), "fit_logloss": fit_ll,
            "adj": adj, "z": z, "state": state, "n_grown": grown, "n_qb_games": len(games)}


# --------------------------------------------------------------- backtest ----
def _ll(p: float, y: float) -> float:
    p = min(max(p, 1e-6), 1 - 1e-6)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def backtest(sport: str, finals: List[Dict[str, Any]], lines: Dict[str, Any],
             params: Dict[str, float], adj=None, keep_rows: bool = False) -> Dict[str, Any]:
    """Walk-forward over this season's DK-priced games: before each game date,
    rate with every earlier final; compare log loss of Elo, DK no-vig, and the
    blend at each w; simulate the pick rule at the DK close."""
    fin = {(g["date"], g["away"], g["home"]): g for g in finals}
    rows = []
    for eid, ev in lines.items():
        c = ev.get("close") or {}
        p_mkt = _no_vig(c.get("ml_home"), c.get("ml_away"))
        try:
            ct = dt.datetime.fromisoformat(str(ev.get("commence")).replace("Z", "+00:00"))
        except Exception:
            continue
        d = _et_day(ct)
        k = (d, _norm_team(sport, ev.get("away")), _norm_team(sport, ev.get("home")))
        g = fin.get(k)
        if p_mkt is None or not g or g["home_score"] == g["away_score"]:
            continue
        rows.append((d, k, g, p_mkt, c))
    rows.sort(key=lambda r: r[0])
    out = []
    elo, cursor = Elo(sport, params["k"], params["hfa"], params["carry"]), 0
    for d, k, g, p_mkt, c in rows:
        while cursor < len(finals) and finals[cursor]["date"] < d:
            elo.new_season(_season_key(sport, finals[cursor]["date"]))
            elo.update(finals[cursor])
            cursor += 1
        elo.new_season(_season_key(sport, d))
        p_elo = elo.p_home(k[2], k[1], g.get("neutral"))
        if adj is not None:
            p_elo = _sig(_logit(p_elo) + adj(k))
        out.append({"date": d, "matchup": f"{k[1]} @ {k[2]}", "y": 1.0 if g["home_score"] > g["away_score"] else 0.0,
                    "p_elo": p_elo, "p_mkt": p_mkt,
                    "ml_home": c.get("ml_home"), "ml_away": c.get("ml_away")})
    n = len(out)
    if not n:
        return {"n": 0}
    ll_mkt = sum(_ll(r["p_mkt"], r["y"]) for r in out) / n
    ll_elo = sum(_ll(r["p_elo"], r["y"]) for r in out) / n
    by_w = {}
    for w in W_GRID:
        by_w[w] = sum(_ll(_sig(_logit(r["p_mkt"]) + w * (_logit(r["p_elo"]) - _logit(r["p_mkt"]))), r["y"])
                      for r in out) / n
    w_best = min(by_w, key=by_w.get)

    def sim(w: float, edge: float) -> Dict[str, Any]:
        bets, units, wins = 0, 0.0, 0
        for r in out:
            p = _sig(_logit(r["p_mkt"]) + w * (_logit(r["p_elo"]) - _logit(r["p_mkt"])))
            for side, pp, px in (("home", p, r["ml_home"]), ("away", 1 - p, r["ml_away"])):
                dd = _dec(px)
                if dd and pp * dd - 1 >= edge:
                    won = (r["y"] == 1.0) == (side == "home")
                    bets += 1
                    wins += won
                    units += (dd - 1) if won else -1.0
        return {"bets": bets, "wins": wins, "units": round(units, 2),
                "roi_pct": round(units / bets * 100, 1) if bets else None}

    # w is FITTED, so its in-sample sim flatters it. Report the honest
    # out-of-sample number too: w fitted on the first half, applied to the second.
    half = n // 2
    first, second = out[:half], out[half:]
    w_first = min(W_GRID, key=lambda w: sum(_ll(_sig(_logit(r["p_mkt"]) + w * (_logit(r["p_elo"]) - _logit(r["p_mkt"]))), r["y"]) for r in first)) if first else 0.0
    keep = out
    out = second
    oos = sim(w_first, MIN_EDGE)
    out = keep
    # Paired bootstrap of the log-loss gain over the market at the fitted w
    # (1,000 resamples, fixed seed): is the improvement distinguishable from 0?
    import random
    rng = random.Random(7)
    gains = [_ll(r["p_mkt"], r["y"]) - _ll(_sig(_logit(r["p_mkt"]) + w_best * (_logit(r["p_elo"]) - _logit(r["p_mkt"]))), r["y"])
             for r in out]
    boots = sorted(sum(gains[rng.randrange(n)] for _ in range(n)) / n for _ in range(1000))
    ci = (round(boots[50], 4), round(boots[949], 4))
    return {**({"_rows": out} if keep_rows else {}),
            "n": n, "first_date": out[0]["date"], "last_date": out[-1]["date"],
            "logloss_gain_vs_market": round(sum(gains) / n, 4), "logloss_gain_ci90": ci,
            "logloss_market": round(ll_mkt, 4), "logloss_elo": round(ll_elo, 4),
            "logloss_by_w": {str(w): round(v, 4) for w, v in by_w.items()},
            "w_fitted": w_best, "logloss_blend": round(by_w[w_best], 4),
            "sim_in_sample": sim(w_best, MIN_EDGE),
            "sim_out_of_sample": dict(oos, w_from_first_half=w_first, n_games=len(second)),
            "home_win_rate": round(sum(r["y"] for r in out) / n, 3)}


# ------------------------------------------------------------------- lean ----
# (2026-11-11) Brandon: "it would be nice if you had a play of the day for each
# of the 4 sports when they play." A desk whose verdict is NO EDGE makes no EV
# picks, and the lean study showed betting the model AGAINST DraftKings loses
# (docs/ODDS-INTEGRITY.md). So the per-sport play on a day with no desk pick is
# a LEAN, chosen where the model and the market AGREE, never where they fight:
#   a side that is the favourite by BOTH the desk model and DraftKings' no-vig
#   price (each >= 55%), priced no shorter than -200; one per sport per day, the
#   one with the highest min(model, DK) probability.
# (2026-11-13) The cap moved from -300 to -200 on PRODUCT grounds, not results:
# Brandon: "it just seems like the model is taking the largest favorites as the
# play". At -300 the featured play was routinely a -250 to -300 favourite that
# pays ~0.35u; at -200 it pays >= 0.50u. Expected value is unchanged (the book's
# margin either way). Five selection rules were backtested first and none beats
# the market; no rule was chosen for its record (docs/ODDS-INTEGRITY.md).
# It is not an edge: at the no-vig price its expected value is the book's margin
# (about -4% on a DraftKings moneyline). It is labelled as a lean, logged under its own ledger source
# (never curated), and its walk-forward record is published next to it. The
# rule was written down before its record was computed and is not tuned.
LEAN_RULE = {"min_prob": 0.55, "max_juice": -200}
LEAN_RULE_TEXT = ("Model lean: the side that both the desk model and DraftKings' no-vig price make the favourite "
                  "(each at least 55%), priced no shorter than -200; the one game per day where the lower of the "
                  "two probabilities is highest. Not a proven edge: at DraftKings' own no-vig probability the "
                  "expected value is the book's margin.")


def lean_side(p_model_home: Optional[float], ml_home, ml_away) -> Optional[Dict[str, Any]]:
    """The lean on one game under LEAN_RULE, or None."""
    p_dk = _no_vig(ml_home, ml_away)
    if p_dk is None or p_model_home is None:
        return None
    best = None
    for side, pm, pk, px in (("home", p_model_home, p_dk, ml_home), ("away", 1 - p_model_home, 1 - p_dk, ml_away)):
        dd = _dec(px)
        try:
            juice_ok = float(px) >= LEAN_RULE["max_juice"]
        except (TypeError, ValueError):
            juice_ok = False
        if not dd or not juice_ok or pm < LEAN_RULE["min_prob"] or pk < LEAN_RULE["min_prob"]:
            continue
        score = min(pm, pk)
        if best is None or score > best["score"]:
            best = {"side": side, "market": f"ML_{side.upper()}", "score": round(score, 4),
                    "prob_model": round(pm, 4), "prob_dk": round(pk, 4), "book_american": px,
                    "fair_american": _american(pk), "ev_at_dk_no_vig": round(pk * dd - 1, 4)}
    return best


def lean_backtest(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Walk-forward record of LEAN_RULE on this season's DK-priced games: one
    lean per day, 1u at the DraftKings close."""
    by_day: Dict[str, Dict[str, Any]] = {}
    for r in rows or []:
        ln = lean_side(r.get("p_elo"), r.get("ml_home"), r.get("ml_away"))
        if not ln:
            continue
        cur = by_day.get(r["date"])
        if cur is None or ln["score"] > cur["lean"]["score"]:
            by_day[r["date"]] = {"row": r, "lean": ln}
    w = l = 0
    units = ev_sum = 0.0
    for d in sorted(by_day):
        r, ln = by_day[d]["row"], by_day[d]["lean"]
        won = (r["y"] == 1.0) == (ln["side"] == "home")
        dd = _dec(ln["book_american"])
        w += won
        l += (not won)
        units += (dd - 1) if won else -1.0
        ev_sum += ln["ev_at_dk_no_vig"]
    n = w + l
    days = len({r["date"] for r in rows or []})
    return {"n": n, "wins": w, "losses": l, "units": round(units, 2),
            "roi_pct": round(units / n * 100, 1) if n else None,
            "expected_roi_pct_at_no_vig": round(ev_sum / n * 100, 1) if n else None,
            "game_days": days, "days_with_a_lean": n,
            "first_date": min(by_day) if by_day else None, "last_date": max(by_day) if by_day else None,
            "note": ("1u per lean at the DraftKings close, one per game day. A favourite-only rule: the record "
                     "is expected to sit near the book's margin over time, whatever a short run shows.")}


def fit_params(sport: str, finals: List[Dict[str, Any]], season_start: str) -> Dict[str, float]:
    """Pick K / HFA by walk-forward log loss on LAST season only (no peeking at
    the season being judged)."""
    base = PARAMS[sport]
    ks = [base["k"] * f for f in (0.5, 0.75, 1.0, 1.25, 1.5)]
    hs = [base["hfa"] * f for f in (0.0, 0.5, 1.0, 1.5, 2.0)]
    prior = [g for g in finals if g["date"] < season_start]
    best, best_ll = dict(base), None
    for k in ks:
        for h in hs:
            e = Elo(sport, k, h, base["carry"])
            ll, n, first_season = 0.0, 0, None
            for g in prior:
                s = _season_key(sport, g["date"])
                first_season = first_season or s
                e.new_season(s)
                # score only after a burn-in (first 1/4 of the prior season)
                if g["home_score"] != g["away_score"] and n >= 0:
                    ll += _ll(e.p_home(g["home"], g["away"], g.get("neutral")),
                              1.0 if g["home_score"] > g["away_score"] else 0.0)
                    n += 1
                e.update(g)
            if n and (best_ll is None or ll / n < best_ll):
                best_ll, best = ll / n, {"k": k, "hfa": h, "carry": base["carry"]}
    best["prior_logloss"] = round(best_ll, 4) if best_ll else None
    return best


# ------------------------------------------------------------------ lines ----
def grow_lines(sport: str) -> Dict[str, Any]:
    """Merge today's DK pre-game snapshots into dk_lines_<sport>.json."""
    p = os.path.join(DATA_DIR, f"dk_lines_{sport}.json")
    doc = _load(p) or {"sport": sport.upper(), "events": {}}
    ev = doc.setdefault("events", {})
    # (2026-11-13) the first run of a NEW history meets every listed game mid-life: its first
    # snapshot is not the market's open, so those games are marked open_late (no move signal)
    new_history = not ev
    odds = _load(os.path.join(DATA_DIR, "espn_odds.json"))
    ga = str(odds.get("generated_at"))[:19]
    n = 0
    for g in _odds_games(odds):
        m = g.get("market") or {}
        if g.get("sport") != sport.upper() or g.get("status") != "pre" or not g.get("event_id") or m.get("ml_home") is None:
            continue
        snap = {k: m.get(k) for k in ("ml_home", "ml_away", "total", "over_price", "under_price", "spread",
                                      "spread_home_line", "spread_home_price", "spread_away_line", "spread_away_price")}
        snap["at"] = ga
        row = ev.setdefault(str(g["event_id"]), {"matchup": g.get("matchup"), "home": g.get("home"),
                                                  "away": g.get("away"), "commence": g.get("commence_time"),
                                                  "open": snap, **({"open_late": True} if new_history else {})})
        row["close"] = snap
        row["commence"] = g.get("commence_time") or row.get("commence")
        n += 1
    doc["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    doc["n_events"] = len(ev)
    _dump(p, doc)
    return ev


# ------------------------------------------------------------ move signals ----
# (2026-11-13) Does the model point at the side the market will MOVE toward? The backtest
# (tools/move_study.py) says yes on all three sports, but NBA and NFL there use hindsight
# (who actually played / started), and lines move on exactly that news; NHL (projected
# goalies) is clean at +0.67 pts CLV yet still -2.9% EV at the close. Only a forward test
# settles it. A SIGNAL is recorded the first time the desk sees a game whose live model
# differs from DraftKings' no-vig price by >= MOVE_GAP: side, model probability, price. It
# is scored after the start against the last pre-start snapshot. Signals are NOT picks: they
# are never shown as bets, never enter the ledger, and the gate is CLV, not W-L.
MOVE_GAP = 0.04
MOVE_LATE_H = 6.0        # the first desk run must come within 6h of the open snapshot
MOVE_LOG = os.path.join(DATA_DIR, "move_signals.json")


def move_signals(sport: str, board_rows: List[Dict[str, Any]], lines: Dict[str, Any],
                 now: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """Record first-sight signals for this sport's board rows, score the started ones,
    return the sport's summary. Append-only per event: a recorded signal never changes."""
    now = now or dt.datetime.now(dt.timezone.utc)
    log = _load(MOVE_LOG) or {}
    sigs = log.setdefault("signals", {})
    for r in board_rows:
        eid = str(r.get("event_id") or "")
        if not eid or f"{sport}:{eid}" in sigs or r.get("p_home_elo") is None or r.get("p_home_dk") is None:
            continue
        # (2026-11-13 review) The signal is priced at the game's OPEN snapshot from the line history
        # (whoever took it: a desk run or close-capture), against the model on the first desk run
        # after it. Requiring the desk run itself to take the open lost every game whose open was
        # taken by close-capture or by a run that failed after grow_lines. A game whose history
        # began mid-life (open_late) or whose first desk run comes > MOVE_LATE_H after the open
        # is counted as seen, with no side.
        ev_l = lines.get(eid) or {}
        op = ev_l.get("open") or {}
        p_open = _no_vig(op.get("ml_home"), op.get("ml_away"))
        seen_at = (r.get("quote") or {}).get("observed_at") or now.isoformat(timespec="seconds")
        try:
            hrs = (dt.datetime.fromisoformat(str(seen_at)[:19]) - dt.datetime.fromisoformat(str(op.get("at"))[:19])).total_seconds() / 3600
        except Exception:
            hrs = None
        at_open = (p_open is not None and hrs is not None and 0 <= hrs <= MOVE_LATE_H and not ev_l.get("open_late"))
        gap = r["p_home_elo"] - (p_open if p_open is not None else r["p_home_dk"])
        rec = {"sport": sport.upper(), "event_id": eid, "matchup": r.get("matchup"), "commence": r.get("commence"),
               "seen_at": seen_at, "open_at": op.get("at"), "hours_after_open": round(hrs, 2) if hrs is not None else None,
               "p_model_home": r["p_home_elo"], "p_open_home": p_open, "p_dk_home_now": r["p_home_dk"],
               "gap": round(gap, 4), "at_open": at_open}
        if abs(gap) >= MOVE_GAP and at_open:
            side = "home" if gap > 0 else "away"
            rec.update(side=side, price=op.get("ml_home") if side == "home" else op.get("ml_away"))
        sigs[f"{sport}:{eid}"] = rec          # every first sight is kept (gap < MOVE_GAP has no side): the denominator
    # score this sport's started signals with a side
    scored = []
    for k, s in sigs.items():
        if s.get("sport") != sport.upper() or not s.get("side") or s.get("price") is None:
            continue
        ev = lines.get(s["event_id"]) or {}
        c = ev.get("close") or {}
        try:
            started = dt.datetime.fromisoformat(str(ev.get("commence") or s.get("commence")).replace("Z", "+00:00")) <= now
        except Exception:
            started = False
        px_c = c.get("ml_home") if s["side"] == "home" else c.get("ml_away")
        fair = _no_vig(c.get("ml_home"), c.get("ml_away"))
        d_o, d_c = _dec(s["price"]), _dec(px_c)
        if not (started and d_o and d_c and fair is not None):
            continue
        pf = fair if s["side"] == "home" else 1 - fair
        s["clv_pts"] = round((1 / d_c - 1 / d_o) * 100, 2)
        s["clv_ev"] = round(pf * d_o - 1, 4)
        s["close_price"] = px_c
        scored.append(s)
    log["note"] = ("Line-move signals (forward test, not picks): the side the desk model favoured by >= "
                   f"{int(MOVE_GAP * 100)} points over DraftKings' no-vig price when a game first appeared, "
                   "scored against the last pre-start price.")
    log["generated_at"] = now.isoformat(timespec="seconds")
    _dump(MOVE_LOG, log)
    n = len(scored)
    open_n = sum(1 for s in sigs.values() if s.get("sport") == sport.upper() and s.get("side") and "clv_pts" not in s)
    return {"gap": MOVE_GAP, "n_seen": sum(1 for s in sigs.values() if s.get("sport") == sport.upper()),
            "n_signals_open": open_n, "n_scored": n,
            "avg_clv_pts": round(sum(s["clv_pts"] for s in scored) / n, 2) if n else None,
            "beat_close_pct": round(sum(1 for s in scored if s["clv_pts"] > 0) / n * 100, 1) if n else None,
            "avg_clv_ev_pct": round(sum(s["clv_ev"] for s in scored) / n * 100, 2) if n else None,
            "since": min((s.get("seen_at") or "" for s in sigs.values() if s.get("sport") == sport.upper()), default=None)}


CLOSE_STALE_MIN = 60     # same standard as the board record (all_picks_tracker.CLOSE_STALE_MIN)


def _close_early(ev: Dict[str, Any]) -> bool:
    """True when the event's "close" snapshot was taken more than CLOSE_STALE_MIN before the start (or has
    no timestamp): GitHub's scheduler skips runs, so the last snapshot can be hours old. That is not a
    closing line, and CLV against it is not CLV."""
    try:
        st = dt.datetime.fromisoformat(str(ev.get("commence")).replace("Z", "+00:00"))
        at = dt.datetime.fromisoformat(str((ev.get("close") or {}).get("at")).replace("Z", "+00:00"))
        st = st if st.tzinfo else st.replace(tzinfo=dt.timezone.utc)
        at = at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)
        return (st - at).total_seconds() / 60 > CLOSE_STALE_MIN
    except Exception:
        return True


def forward_test(sport: str, lines: Dict[str, Any]) -> Dict[str, Any]:
    """Score the desk's LOGGED picks (ledger source <sport>_game_ml) two ways:
    W-L/units at the logged DK price, and closing-line value -- the logged
    price's EV at DraftKings' no-vig closing probability (the last pre-game
    snapshot; for games not yet started, the latest one, marked open). CLV
    converges far faster than W-L: a model that beats the close on average is
    seeing something before the market does; one that doesn't, isn't."""
    led = _load(os.path.join(DATA_DIR, "all_picks_ledger.json"))
    rows = [p for p in (led.get("picks") or []) if p.get("source") == f"{sport}_game_ml" and not p.get("voided")]
    now = dt.datetime.now(dt.timezone.utc)
    out, clvs, beat = [], [], 0
    by_model: Dict[str, Dict[str, Any]] = {}
    w = l_ = 0
    units = 0.0
    for p in rows:
        ev = lines.get(str(p.get("event_id") or "")) or {}
        c = ev.get("close") or {}
        side = "home" if str(p.get("market", "")).upper().endswith("HOME") else "away"
        fair_h = _no_vig(c.get("ml_home"), c.get("ml_away"))
        dd = _dec(p.get("book_american"))
        try:
            started = dt.datetime.fromisoformat(str(ev.get("commence")).replace("Z", "+00:00")) <= now
        except Exception:
            started = False
        clv, pts = None, None
        close_px = c.get("ml_home") if side == "home" else c.get("ml_away")
        dc = _dec(close_px)
        if fair_h is not None and dd and dc:
            pf = fair_h if side == "home" else 1 - fair_h
            clv = round(pf * dd - 1, 4)                     # EV of our price at the no-vig close (vig included)
            pts = round((1 / dc - 1 / dd) * 100, 2)          # implied-prob points we beat the close by
            early = started and _close_early(ev)
            clvs.append((clv, pts, started, early))
            beat += pts > 0
            if started and not early:                        # versions are compared on played games with a real close
                bm = by_model.setdefault(p.get("desk_model") or "v1", {"n": 0, "sum_pts": 0.0, "beat": 0})
                bm["n"] += 1
                bm["sum_pts"] += pts
                bm["beat"] += pts > 0
        res = p.get("result")
        # the ledger writes 'won' / 'lost' (2026-11-02: read as 0-0 after Week 9 settled 5-4)
        if p.get("settled") and res in ("won", "lost", "win", "loss") and dd:
            won = res in ("won", "win")
            w += won
            l_ += not won
            units += (dd - 1) if won else -1.0
        out.append({"date": p.get("date"), "matchup": p.get("player_or_matchup"), "market": p.get("market"),
                    "event_id": str(p.get("event_id") or "") or None,
                    "logged_price": p.get("book_american"),
                    "close_price": c.get("ml_home") if side == "home" else c.get("ml_away"),
                    "close_final": started, "close_early": bool(started and clv is not None and _close_early(ev)),
                    "clv_ev": clv, "clv_pts": pts, "result": res})
    # (2026-11-13 correction) The headline CLV is over STARTED games only. It used to average
    # open picks too, whose "close" is merely today's line: on 11/13 that read +1.76 pts over
    # 31 picks while the 18 played games averaged -0.02 pts (EV at the close -2.5%) -- the
    # whole gain was open picks the market had moved toward. Open picks are reported apart.
    # (2026-12-09) Same standard as the board record: a "close" snapshot taken more than CLOSE_STALE_MIN
    # before the start is excluded from the averages and counted apart (30 of the NFL desk's 65 played
    # picks on 12/9). The median is reported because a few picks logged a week or more ahead carry the mean.
    done = [c for c in clvs if c[2] and not c[3]]
    early_done = [c for c in clvs if c[2] and c[3]]
    live = [c for c in clvs if not c[2]]
    n = len(done)
    _pts = sorted(c[1] for c in done)
    median = None if not n else round(_pts[n // 2] if n % 2 else (_pts[n // 2 - 1] + _pts[n // 2]) / 2, 2)
    # a game where the desk logged one side and, later, the other (the quarterback picture changed)
    _sides: Dict[Any, set] = {}
    for p in rows:
        _sides.setdefault((str(p.get("date"))[:10], p.get("player_or_matchup")), set()).add(str(p.get("market", "")).upper())
    both = sorted(f"{k[0]} {k[1]}" for k, v in _sides.items() if len(v) > 1)
    return {"n_logged": len(rows), "settled_w": w, "settled_l": l_, "units": round(units, 2),
            "avg_clv_ev": round(sum(c[0] for c in done) / n, 4) if n else None,
            "avg_clv_pts": round(sum(c[1] for c in done) / n, 2) if n else None,
            "beat_close_pct": round(sum(1 for c in done if c[1] > 0) / n * 100, 1) if n else None,
            "flat_close_pct": round(sum(1 for c in done if c[1] == 0) / n * 100, 1) if n else None, "n_clv": n,
            "median_clv_pts": median,
            "n_clv_early_close": len(early_done),
            "avg_clv_pts_early_close": round(sum(c[1] for c in early_done) / len(early_done), 2) if early_done else None,
            "close_stale_min": CLOSE_STALE_MIN,
            "both_sides": both,
            "open": {"n": len(live),
                     "avg_pts_vs_current": round(sum(c[1] for c in live) / len(live), 2) if live else None,
                     "ahead": sum(1 for c in live if c[1] > 0), "behind": sum(1 for c in live if c[1] < 0),
                     "note": "open picks against TODAY's line, not a close: the market can still move back"},
            "n_close_final": sum(1 for r in out if r["close_final"] and r["clv_ev"] is not None and not r["close_early"]),
            "by_model": {k: {"n": v["n"], "avg_clv_pts": round(v["sum_pts"] / v["n"], 2),
                             "beat_close_pct": round(v["beat"] / v["n"] * 100, 1)} for k, v in by_model.items()},
            "picks": out[-40:]}


def ng_score(gm: Dict[str, Any]) -> Dict[str, Any]:
    """ESPN starter-call accuracy vs the boxscore starter (from the log)."""
    import nhl_goalies as ng
    try:
        return ng.score_probables(ng.ordered_games())
    except Exception as e:
        return {"error": repr(e)}


# ------------------------------------------------------------------- run ----
def run_sport(sport: str) -> Dict[str, Any]:
    finals = load_finals(sport)
    lines = grow_lines(sport)
    today = dt.date.today()
    season_start = {"nfl": f"{_season_key('nfl', today.isoformat())}-08-01",
                    "nhl": f"{_season_key('nhl', today.isoformat())}-09-01",
                    "nba": f"{_season_key('nba', today.isoformat())}-09-01",
                    "ncaab": f"{_season_key('ncaab', today.isoformat())}-09-01"}[sport]
    params = fit_params(sport, finals, season_start)
    gm, extra = None, {}
    if sport == "nhl":
        gm = nhl_goalie_model(finals, params, season_start)
        bt_base = backtest(sport, finals, lines, params)
        bt_proj = backtest(sport, finals, lines, params, adj=gm["adj"]["proj"], keep_rows=True)
        lean_rows = bt_proj.pop("_rows", [])     # leans are made before starters are confirmed: projected model
        # NHL picks are made only once BOTH starters are confirmed, so the model
        # being bet -- and judged -- is the known-starter one.
        bt = backtest(sport, finals, lines, params, adj=gm["adj"]["known"])
        keys = ("n", "logloss_market", "logloss_elo", "logloss_blend", "w_fitted", "logloss_gain_vs_market",
                "logloss_gain_ci90", "sim_out_of_sample")
        extra["goalie_model"] = {
            "method": ("Logistic model on walk-forward Elo + EWMA expected-goals differential (shot-level xG "
                       "from the NHL play-by-play, fitted on 2024-25) + goalie edge (goals saved above expected per "
                       "xG faced, 60-xG prior, vs the team's last-20-starts average, x league xG faced per game) + "
                       "back-to-back rest, fitted on last season only (v3, 2026-12-15; v2 used shots on goal and "
                       "save-% GSAA -- docs/NHL-XG-STUDY.md). Picks only once ESPN lists BOTH starters as Confirmed, priced "
                       "with the known-starter model (the headline backtest); until then the board shows the "
                       "projected model (ESPN's Expected goalie, else the team's primary by P(start))."),
            "betas_projected": gm["betas"]["proj"], "betas_known_starter": gm["betas"]["known"],
            "beta_labels": ["logit(Elo)", "per goal of EWMA xG differential", "per goal of goalie GSAx edge",
                            "per back-to-back advantage", "intercept"],
            "fit_n_last_season": gm["fit_n"], "fit_logloss_last_season": gm["fit_logloss"],
            "n_goalie_games": gm["n_goalie_games"], "n_boxscores_added_today": gm["n_grown"],
            "n_xg_games": gm["n_xg_games"], "n_xg_games_added_today": gm["n_xg_added_today"],
            "backtest_elo_only": {k: bt_base.get(k) for k in keys},
            "backtest_projected": {k: bt_proj.get(k) for k in keys},
            "starters_source": "ESPN NHL scoreboard probableStartingGoalie (Expected / Confirmed)",
            "espn_starter_accuracy": ng_score(gm),
        }
    elif sport == "nba":
        # v3 (2026-12-15): Elo + lineup value + rest (nba_avail). v2 used abnormal value missing; v1 Elo only.
        # The gate below still decides whether it bets.
        am = nba_avail_model(finals, params, season_start)
        bt_base = backtest(sport, finals, lines, params)
        bt = backtest(sport, finals, lines, params, adj=am["adj"], keep_rows=True)
        lean_rows = bt.pop("_rows", [])
        keys = ("n", "logloss_market", "logloss_elo", "logloss_blend", "w_fitted", "logloss_gain_vs_market",
                "logloss_gain_ci90", "sim_out_of_sample")
        extra["avail_model"] = {
            "method": ("Logistic model on walk-forward Elo + lineup value (expected minutes x Game Score per minute "
                       "above replacement of the players who take the floor, rated from their own box scores "
                       "wherever they played, capped at 240 minutes, home minus away) + back-to-back rest, fitted "
                       "on last season only with the players who actually appeared. Live: the roster minus ESPN's "
                       "injury report (Out = out, Day-To-Day = half); a game with a material Day-To-Day player is "
                       "not picked. Chosen by a pre-registered test (docs/NBA-LINEUP-STUDY.md)."),
            "betas": am["betas"],
            "beta_labels": ["logit(Elo)", "per Game Score point of lineup value (home - away)",
                            "per back-to-back advantage", "intercept"],
            "fit_n_last_season": am["fit_n"], "fit_logloss_last_season": am["fit_logloss"],
            "n_player_games_store": am["n_player_games"], "n_games_added_today": am["n_grown"],
            "backtest_elo_only": {k: bt_base.get(k) for k in keys},
            "constants_chosen_on": "2025-26 season only (split-half CV); this season looked at once, 2026-11-11",
            "finding_2026_11_11": ("On last season the availability terms cut log loss 0.599 -> 0.585. On this "
                                   "season's DK-priced games the model is NOT better than Elo alone and far from the "
                                   "DraftKings close; the verdict stays NO EDGE."),
            "finding_2026_12_15": ("Lineup value replaced abnormal value missing (pre-registered, one run): "
                                   "model log loss on this season's DK-priced games 0.6406 -> 0.6137, blend "
                                   "0.6028 vs DraftKings 0.6029. Closer to the market, still not proven."),
        }
    elif sport == "ncaab":
        # v1: margin Elo only (no roster / injury data for 360 teams yet). Research only.
        bt = backtest(sport, finals, lines, params, keep_rows=True)
        lean_rows = bt.pop("_rows", [])
        extra["research_only"] = ("College basketball desk, research only (2026-11-13): margin Elo fitted on last "
                                  "season, shown on the board as a model side for information. No picks and no leans "
                                  "until it has a DraftKings price history to be judged against and Brandon promotes it.")
        qm = gm = None
    else:
        qm = nfl_qb_model(finals, params, season_start)
        bt_base = backtest(sport, finals, lines, params)
        bt = backtest(sport, finals, lines, params, adj=qm["adj"], keep_rows=True)
        lean_rows = bt.pop("_rows", [])
        keys = ("n", "logloss_market", "logloss_elo", "logloss_blend", "w_fitted", "logloss_gain_vs_market",
                "logloss_gain_ci90", "sim_out_of_sample")
        extra["qb_model"] = {
            "method": ("Logistic model on walk-forward Elo + QB edge (ANY/A per dropback, 250-dropback prior "
                       "toward replacement level, vs the team's last-8-starts average, x 35 dropbacks), fitted "
                       "on last season with the actual starter. Live: projected starter from the last start / "
                       "regular + ESPN's injury report; an uncertain QB situation blocks the pick."),
            "betas": qm["betas"], "beta_labels": ["logit(Elo)", "per 10 yds/game of QB edge", "intercept"],
            "fit_n_last_season": qm["fit_n"], "fit_logloss_last_season": qm["fit_logloss"],
            "n_qb_games": qm["n_qb_games"], "n_games_added_today": qm["n_grown"],
            "backtest_elo_only": {k: bt_base.get(k) for k in keys},
        }
        gm = None
    oos = bt.get("sim_out_of_sample") or {}
    beats_market = bool(bt.get("n", 0) >= MIN_BACKTEST_N and bt.get("logloss_blend", 9) < bt.get("logloss_market", 0))
    # a weight that doesn't beat the market at 4 decimals is noise: lean on nothing
    w = bt.get("w_fitted", 0.0) if beats_market else 0.0
    if sport in RESEARCH_ONLY:
        w = 0.0                                  # research only: never a pick, whatever the backtest says
    ci_lo = (bt.get("logloss_gain_ci90") or (0, 0))[0]
    proven = beats_market and ci_lo > 0 and (oos.get("bets") or 0) >= 50 and (oos.get("roi_pct") or -1) > 0
    if not beats_market:
        verdict = ("NO EDGE: the model adds nothing to DraftKings' price on this season's games (the "
                   "best blend is DK's own number) -- no picks")
    elif not proven:
        verdict = ("UNPROVEN: the blend edges the DK close on this season's games, but the gain's 90% interval "
                   f"includes zero or the out-of-sample test is under 50 bets ({oos.get('bets') or 0}). Picks are "
                   "logged at the DK price as a forward test -- NOT curated")
    else:
        verdict = ("PROMISING: the gain over the DK close is outside noise and the out-of-sample half is "
                   "profitable over 50+ bets -- curated only on Brandon's call")
    if sport in RESEARCH_ONLY:
        verdict = ("RESEARCH ONLY: a model side for information; no picks or leans until this desk has a "
                   f"DraftKings price history to be judged against ({bt.get('n', 0)} DK-priced games so far) and "
                   "Brandon promotes it")
    elo = replay(sport, finals, params)
    board = []
    odds = _load(os.path.join(DATA_DIR, "espn_odds.json"))
    probs = {}
    if gm:
        import nhl_goalies as ng
        dates = []
        for g in _odds_games(odds):
            if g.get("sport") == "NHL" and g.get("status") == "pre":
                dates.append(ng._et_date(g.get("commence_time")))
        probs = ng.espn_probables(dates)
        if probs:
            ng.log_probables(probs)
        # P(ESPN's "Expected" goalie starts), measured from the starters log
        # (2026-11-02: 13/21 = 62%, not the assumed 90%), lightly smoothed.
        acc = (extra.get("goalie_model") or {}).get("espn_starter_accuracy") or {}
        ex = acc.get("expected") or {}
        if ex.get("n"):
            ng.EXPECTED_P = round((ex["correct"] + 0.9 * 10) / (ex["n"] + 10), 3)
        extra["goalie_model"]["expected_p_used"] = ng.EXPECTED_P
    # (2026-11-13 review) the slate's scheduled games per team and ET date, so a team that plays
    # tonight is on a back-to-back in tomorrow's night-before row (the game is not final yet).
    # Keys as each model's state uses them: NHL = _norm_team, NBA = ESPN abbreviation upper-case.
    sched_n: Dict[str, set] = {}
    sched_a: Dict[str, set] = {}
    for g in _odds_games(odds):
        if g.get("sport") != sport.upper():
            continue
        try:
            gd = _et_day(dt.datetime.fromisoformat(str(g.get("commence_time")).replace("Z", "+00:00")))
        except Exception:
            continue
        for side in ("home", "away"):
            sched_n.setdefault(_norm_team(sport, g.get(side)), set()).add(gd)
            sched_a.setdefault(str(g.get(side) or "").upper(), set()).add(gd)
    if gm:
        gm["state"].scheduled = sched_n
    if sport == "nba" and extra.get("avail_model") and am:
        am["state"].scheduled = sched_a
    for g in _odds_games(odds):
        m = g.get("market") or {}
        if g.get("sport") != sport.upper() or g.get("status") != "pre" or m.get("ml_home") is None:
            continue
        h, a = _norm_team(sport, g.get("home")), _norm_team(sport, g.get("away"))
        p_elo = elo.p_home(h, a, g.get("neutral"))
        p_mkt = _no_vig(m.get("ml_home"), m.get("ml_away"))
        if p_mkt is None:
            continue
        try:
            ct = dt.datetime.fromisoformat(str(g.get("commence_time")).replace("Z", "+00:00"))
            game_date = _et_day(ct)
        except Exception:
            game_date = None
        goalies, may_pick, blocked = None, True, None
        lean_ok = True
        qbs = None
        if sport == "nfl" and extra.get("qb_model") and g.get("event_id"):
            import nfl_qbs as nq
            st = qm["state"]
            inj = nq.injuries(str(g["event_id"]))
            qbs = {"home": nq.project(st, h, inj.get(h, {})), "away": nq.project(st, a, inj.get(a, {}))}
            # (2026-11-16) a projected starter who is NOT the team's regular is checked against ESPN's
            # depth chart: a different QB1 who is not ruled out leaves the starter unsettled (no pick)
            for sd, tm in (("home", h), ("away", a)):
                x = qbs[sd]
                # (2026-11-16) "regular vs last start, injury report doesn't settle it": ESPN's depth-chart
                # QB1 settles it when it names one of the two and he is not questionable / ruled out
                # (11/16: six such holds this week; in every one ESPN's QB1 was the last starter)
                if (not x.get("certain") and x.get("regular") and x.get("last_start") and x["regular"] != x["last_start"]
                        and "(regular) vs" in str(x.get("note") or "") and game_date):
                    season = int(game_date[:4]) if int(game_date[5:7]) >= 8 else int(game_date[:4]) - 1
                    qb1 = nq.depth_qb1(str(g.get(sd) or tm), season)
                    st1 = str((inj.get(tm, {}) or {}).get(str(qb1 or "").lower(), ""))
                    if (qb1 and qb1.lower() in (str(x["regular"]).lower(), str(x["last_start"]).lower())
                            and not st1.startswith("questionable") and not any(st1.startswith(s) for s in nq.OUT_STATUSES)):
                        qid = st.resolve(tm, qb1)
                        if qid:
                            x.update(qb=qb1, qb_id=qid, edge=round(st.edge(tm, qid), 3), certain=True, depth_qb1=qb1,
                                     status=st1 or "active",
                                     note=f"{x['regular']} (regular) vs {x['last_start']} (last start): ESPN's depth chart lists {qb1} as QB1")
                        continue
                if x.get("certain") and x.get("regular") and x.get("qb") and x["qb"] != x["regular"] and game_date:
                    season = int(game_date[:4]) if int(game_date[5:7]) >= 8 else int(game_date[:4]) - 1
                    qb1 = nq.depth_qb1(str(g.get(sd) or tm), season)
                    st1 = str((inj.get(tm, {}) or {}).get(str(qb1 or "").lower(), ""))
                    if qb1 and qb1.lower() != str(x["qb"]).lower() and not any(st1.startswith(s) for s in nq.OUT_STATUSES):
                        x["certain"] = False
                        x["note"] = f"ESPN's depth chart lists {qb1} as QB1; the model projects {x['qb']}"
                        x["depth_qb1"] = qb1
            if qm["betas"]:
                p_elo = _sig(qm["z"](_logit(p_elo), qbs["home"]["edge"] - qbs["away"]["edge"]))
            unsure = [f"{t}: {qbs[sd]['note']}" for sd, t in (("away", a), ("home", h)) if not qbs[sd]["certain"]]
            if unsure:
                may_pick, blocked = False, "QB uncertain -- " + "; ".join(unsure)
                lean_ok = False
        avail = None
        if sport == "nba" and extra.get("avail_model") and g.get("event_id") and game_date:
            import nba_avail as na
            st_a = am["state"]
            inj = na.injuries(str(g["event_id"]))
            # ESPN abbreviations are the store's team keys (GS, NY, UTAH, ...)
            hp = na.project(st_a, str(g.get("home") or h).upper(), game_date, inj.get(str(g.get("home") or h).upper(), {}))
            ap = na.project(st_a, str(g.get("away") or a).upper(), game_date, inj.get(str(g.get("away") or a).upper(), {}))
            if am["betas"]:
                p_elo = _sig(am["z"](_logit(p_elo), hp["lineup_value"] - ap["lineup_value"], float(ap["b2b"]) - float(hp["b2b"])))
            avail = {"home": hp, "away": ap}
            unsure = [f"{t}: {x['uncertain_value']} pts of Day-To-Day value ({', '.join(i['name'] for i in x['listed'] if 'day' in str(i['status']).lower())[:60]})"
                      for t, x in ((a, ap), (h, hp)) if not x["certain"]]
            if unsure:
                may_pick, blocked = False, "availability uncertain -- " + "; ".join(unsure)
                lean_ok = False
        if gm and game_date:
            st = gm["state"]
            pr = probs.get((game_date, a, h)) or {}
            named = {sd: (pr.get(sd) or {}) for sd in ("home", "away")}
            gid = {sd: st.resolve(team, named[sd].get("name")) for sd, team in (("home", h), ("away", a))}
            confirmed = all(named[sd].get("status") == "confirmed" for sd in ("home", "away"))
            hs = st.side(h, game_date, expected=gid["home"] if named["home"].get("status") == "expected" else None)
            as_ = st.side(a, game_date, expected=gid["away"] if named["away"].get("status") == "expected" else None)
            rest, shots = int(as_["b2b"]) - int(hs["b2b"]), st.shots(h, a)
            import nhl_xg as nx
            xs = st.xg
            gx = {sd: nx.gsax_side(xs, st, team, game_date, xs.per_game, starter=gid[sd],
                                   expected=gid[sd] if named[sd].get("status") == "expected" else None,
                                   expected_p=ng.EXPECTED_P)
                  for sd, team in (("home", h), ("away", a))}
            xg_diff = xs.team_xg(h, a)
            if confirmed and gm["betas"]["known"]:
                f = {"gsax_known": gx["home"]["known"] - gx["away"]["known"], "rest": rest, "xg": xg_diff}
                p_elo = _sig(gm["z"]("known", _logit(p_elo), f))
            elif gm["betas"]["proj"]:
                f = {"gsax_proj": gx["home"]["proj"] - gx["away"]["proj"], "rest": rest, "xg": xg_diff}
                p_elo = _sig(gm["z"]("proj", _logit(p_elo), f))
            if not confirmed:
                may_pick, blocked = False, "waiting on both starters to be confirmed"
            goalies = {"status": "confirmed" if confirmed else "projected"}
            for side, x, team in (("home", hs, h), ("away", as_, a)):
                nm, stt = named[side].get("name"), named[side].get("status")
                if stt == "confirmed":
                    g_out = {"projected": nm, "status": "confirmed", "p_start": 1.0,
                             "edge_goals": round(gx[side]["known"], 3), "known_goalie": gid[side] is not None}
                elif stt == "expected":
                    g_out = {"projected": nm, "status": "expected", "p_start": x["p_primary"],
                             "edge_goals": round(gx[side]["proj"], 3), "known_goalie": gid[side] is not None}
                else:
                    likely_primary = x["p_primary"] >= 0.5 or not x["backup"]
                    g_out = {"projected": x["primary"] if likely_primary else x["backup"], "status": "model",
                             "p_start": x["p_primary"] if likely_primary else round(1 - x["p_primary"], 3),
                             "edge_goals": round(gx[side]["proj"], 3)}
                g_out.update({"primary": x["primary"], "backup": x["backup"], "back_to_back": x["b2b"],
                              "edge_basis": "GSAx (goals saved above expected) vs the team's usual starters",
                              "team_xg_form": round((xs.diff.get(team, 0.0)), 3)})
                goalies[side] = g_out
        p = _sig(_logit(p_mkt) + w * (_logit(p_elo) - _logit(p_mkt)))
        row = {"event_id": g.get("event_id"), "matchup": f"{a} @ {h}", "commence": g.get("commence_time"),
               "p_home_elo": round(p_elo, 4), "p_home_dk": round(p_mkt, 4), "p_home": round(p, 4),
               "ml_home": m.get("ml_home"), "ml_away": m.get("ml_away"), "pick": None, "game_date": game_date,
               # the snapshot the DK price was read from (2026-11-03 provenance)
               "quote": {"provenance": "book_snapshot", "book": str(m.get("book") or "draftkings").lower(),
                         "provider": "espn-scoreboard", "observed_at": odds.get("generated_at"),
                         "event_id": g.get("event_id"), "scheduled_start": g.get("commence_time"),
                         "snapshot_id": f"espn_odds@{odds.get('generated_at')}#{g.get('event_id')}"}}
        if goalies:
            row["goalies"] = goalies
        if qbs:
            row["qbs"] = {sd: {k: v for k, v in x.items() if k != "qb_id"} for sd, x in qbs.items()}
        if avail:
            row["avail"] = avail
        if blocked:
            row["pick_blocked"] = blocked
        best = None
        for side, pp, px in (("home", p, m.get("ml_home")), ("away", 1 - p, m.get("ml_away"))):
            dd = _dec(px)
            if dd and w > 0 and may_pick:
                ev = pp * dd - 1
                if ev >= MIN_EDGE and (best is None or ev > best["ev"]):
                    best = {"side": side, "market": f"ML_{side.upper()}", "team": h if side == "home" else a,
                            "prob": round(pp, 4), "book_american": px, "fair_american": _american(pp),
                            "ev": round(ev, 4)}
        row["pick"] = best
        if best is None and lean_ok and sport not in RESEARCH_ONLY:
            ln = lean_side(p_elo, m.get("ml_home"), m.get("ml_away"))
            if ln:
                row["lean"] = dict(ln, team=h if ln["side"] == "home" else a)
        board.append(row)
    return {"model_version": MODEL_VERSION.get(sport), "params": params, "w_used": w, "backtest": bt, "beats_market": beats_market, "proven": proven,
            "verdict": verdict, "ratings": {t: round(v, 1) for t, v in sorted(elo.r.items(), key=lambda x: -x[1])},
            "board": board, "n_picks": sum(1 for r in board if r["pick"]),
            "forward_test": forward_test(sport, lines),
            "move_signals": move_signals(sport, board, lines),
            "lean": {"rule": LEAN_RULE, "rule_text": LEAN_RULE_TEXT, "backtest": lean_backtest(lean_rows)},
            **extra}


def run() -> Dict[str, Any]:
    out = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"),
           "method": ("Margin-of-victory Elo (K/HFA fitted on last season), blended toward the DraftKings "
                      "no-vig price by a walk-forward-fitted weight; picks only at >= "
                      f"{int(MIN_EDGE * 100)}% EV at the DK price."),
           "sports": {}}
    for s in ("nfl", "nhl", "nba", "ncaab"):
        try:
            out["sports"][s] = run_sport(s)
        except Exception as e:   # a desk failure must not take the other down
            out["sports"][s] = {"error": repr(e), "board": [], "n_picks": 0}
    _dump(OUT, out)
    return out


if __name__ == "__main__":
    o = run()
    for s, d in o["sports"].items():
        bt = d.get("backtest") or {}
        print(f"{s.upper()}: params {d.get('params')} | backtest n={bt.get('n')} "
              f"LL mkt {bt.get('logloss_market')} elo {bt.get('logloss_elo')} blend {bt.get('logloss_blend')} "
              f"gain {bt.get('logloss_gain_vs_market')} ci90 {bt.get('logloss_gain_ci90')} "
              f"(w={bt.get('w_fitted')}) | in-sample {bt.get('sim_in_sample')} | OOS {bt.get('sim_out_of_sample')}")
        print(f"   w used {d.get('w_used')} -> {d.get('n_picks')} picks today | {d.get('verdict')}")
