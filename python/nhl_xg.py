"""
EdgeStat -- NHL expected goals (xG) for the game-lines desk (2026-12-15).

WHY: the NHL desk (Elo + EWMA shots-on-goal + goalie GSAA + rest) sits level with the
DraftKings close (log loss 0.6510 vs 0.6511 on 531 games through 12/14: UNPROVEN, w 0.15,
almost no 4% picks). The 10/28 entry in CLAUDE.md names the next lever: shot QUALITY.
A shot from the slot and a shot from the blue line both count as one "shot on goal";
expected goals weighs each unblocked attempt by how often that kind of attempt scores.

WHAT (all from the public NHL play-by-play, api-web.nhle.com/v1/gamecenter/{id}/play-by-play):
  1. A shot-level xG model: logistic regression on distance, angle, shot type, rebound
     (same team's shot on goal within 3 s), rush (previous event outside the offensive
     zone within 4 s) and manpower (power play / shorthanded). Empty-net attempts,
     shootouts and penalty shots are left out. FITTED ON THE 2024-25 SEASON ONLY.
  2. Per-game team totals: xG for/against in all situations and at 5-on-5.
  3. Per-goalie goals saved above EXPECTED (GSAx = xG faced - goals allowed): a better
     read of a goalie than save % because it knows which shots were hard.

Store: data/nhl_xg_games.json (one row per game, keyed by NHL game id) and the fitted
coefficients in data/nhl_xg_model.json. Seeded by tools/build_nhl_xg_seed.py (runs in
GitHub Actions: this host can't reach the NHL API from a laptop sandbox), grown here each
run from the last few days of play-by-play (network failure = 0, never fatal).

None of this is a model input until tools/nhl_xg_study.py has judged it walk-forward against
the DraftKings close with the desk's unchanged gate (docs/NHL-XG-STUDY.md).
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
GAMES_PATH = os.path.join(DATA_DIR, "nhl_xg_games.json")
MODEL_PATH = os.path.join(DATA_DIR, "nhl_xg_model.json")
API = "https://api-web.nhle.com/v1"

UNBLOCKED = ("shot-on-goal", "missed-shot", "goal")
TYPE_GROUPS = {"wrist": "wrist", "snap": "snap", "slap": "slap", "backhand": "backhand",
               "tip-in": "tip", "deflected": "tip", "wrap-around": "wrap"}
TYPE_COLS = ("snap", "slap", "backhand", "tip", "wrap", "other")      # wrist = base
FEATURE_NAMES = ("dist/10", "(dist/10)^2", "angle/45", "angle/45 x dist/10",
                 *[f"type_{t}" for t in TYPE_COLS], "rebound", "rush", "power_play", "shorthanded",
                 "intercept")
GOALIE_PRIOR_XGA = 60.0     # GSAx shrinkage in xG units (~2 seasons of a backup's noise)
XG_ALPHA = 0.08             # EWMA weight on the newest game's xG differential (same memory as shots)


# ------------------------------------------------------------ parsing ----
def _clock(t: Optional[str]) -> int:
    try:
        m, s = str(t).split(":")
        return int(m) * 60 + int(s)
    except Exception:
        return 0


def _sit(code: Optional[str]) -> Optional[Tuple[int, int, int, int]]:
    """situationCode 'abcd' = away goalie in net, away skaters, home skaters, home goalie."""
    s = str(code or "")
    if len(s) != 4 or not s.isdigit():
        return None
    return int(s[0]), int(s[1]), int(s[2]), int(s[3])


def _team_abbr(a: Optional[str]) -> str:
    from nhl_goalies import _team
    return _team(a)


def parse_pbp(pbp: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Unblocked shot attempts of one finished regular-season / playoff game, with the
    geometry and context the xG model needs. None if the game isn't final or has no plays."""
    if not pbp or pbp.get("gameState") not in ("OFF", "FINAL") or pbp.get("gameType") not in (2, 3):
        return None
    plays = pbp.get("plays") or []
    if not plays:
        return None
    home_id = (pbp.get("homeTeam") or {}).get("id")
    away_id = (pbp.get("awayTeam") or {}).get("id")
    gtype = pbp.get("gameType")
    shots: List[Dict[str, Any]] = []
    prev = None          # previous event with coordinates: (abs seconds, team id or None, x, type)
    for p in sorted(plays, key=lambda q: q.get("sortOrder") or 0):
        per = (p.get("periodDescriptor") or {}).get("number") or 0
        ptype = (p.get("periodDescriptor") or {}).get("periodType") or ""
        t = (per - 1) * 1200 + _clock(p.get("timeInPeriod"))
        d = p.get("details") or {}
        x, y = d.get("xCoord"), d.get("yCoord")
        kind = p.get("typeDescKey")
        owner = d.get("eventOwnerTeamId")
        if kind in UNBLOCKED and x is not None and y is not None and owner in (home_id, away_id):
            shootout = ptype == "SO" or (gtype == 2 and per >= 5)
            sit = _sit(p.get("situationCode"))
            if not shootout and sit is not None:
                ag, ask, hsk, hg = sit
                is_home = owner == home_id
                own_sk, opp_sk, opp_g = (hsk, ask, ag) if is_home else (ask, hsk, hg)
                # attacking net: home defends `homeTeamDefendingSide` (left = x -89)
                side = p.get("homeTeamDefendingSide")
                if side in ("left", "right"):
                    s = 1 if (side == "left") == is_home else -1
                else:
                    s = (1 if x >= 0 else -1) * (1 if d.get("zoneCode") != "D" else -1)
                dx, dy = 89 - s * x, abs(y)
                dist = math.hypot(dx, dy)
                angle = math.degrees(math.atan2(dy, dx)) if dx else 90.0
                rebound = rush = 0
                if prev is not None and 0 <= t - prev[0] <= 4:
                    if prev[3] == "shot-on-goal" and prev[1] == owner and t - prev[0] <= 3:
                        rebound = 1
                    elif prev[2] is not None and s * prev[2] < 25 <= s * x:
                        rush = 1        # an offensive-zone attempt right after play outside the zone
                shots.append({
                    "home": int(is_home), "per": per, "t": t,
                    "dist": round(dist, 1), "angle": round(angle, 1),
                    "type": TYPE_GROUPS.get(str(d.get("shotType") or "").lower(), "other"),
                    "rebound": rebound, "rush": rush,
                    "pp": int(own_sk > opp_sk), "sh": int(own_sk < opp_sk),
                    "ev5": int(own_sk == 5 and opp_sk == 5 and opp_g == 1 and (hg if is_home else ag) == 1),
                    "en": int(opp_g == 0),
                    "goal": int(kind == "goal"),
                    "goalie": d.get("goalieInNetId"),
                })
        if x is not None:
            prev = (t, owner, x, kind)
    return {"nhl_id": pbp.get("id"), "date": pbp.get("gameDate"), "game_type": gtype,
            "home": _team_abbr((pbp.get("homeTeam") or {}).get("abbrev")),
            "away": _team_abbr((pbp.get("awayTeam") or {}).get("abbrev")),
            "home_score": (pbp.get("homeTeam") or {}).get("score"),
            "away_score": (pbp.get("awayTeam") or {}).get("score"),
            "shots": shots}


# ------------------------------------------------------------ xG model ----
def features(s: Dict[str, Any]) -> List[float]:
    d, a = s["dist"] / 10.0, min(s["angle"], 120.0) / 45.0
    return [d, d * d, a, a * d, *[1.0 if s["type"] == c else 0.0 for c in TYPE_COLS],
            float(s["rebound"]), float(s["rush"]), float(s["pp"]), float(s["sh"]), 1.0]


def fit(shots: List[Dict[str, Any]], l2: float = 1.0, iters: int = 30) -> List[float]:
    """Ridge logistic regression (Newton / IRLS) on non-empty-net unblocked attempts."""
    import numpy as np
    rows = [s for s in shots if not s["en"]]
    X = np.array([features(s) for s in rows], dtype=float)
    y = np.array([s["goal"] for s in rows], dtype=float)
    b = np.zeros(X.shape[1])
    b[-1] = math.log(max(y.mean(), 1e-3) / max(1 - y.mean(), 1e-3))
    R = l2 * np.eye(X.shape[1])
    R[-1, -1] = 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(X @ b, -30, 30)))
        g = X.T @ (y - p) - R @ b
        H = (X * (p * (1 - p))[:, None]).T @ X + R
        step = np.linalg.solve(H, g)
        b = b + step
        if np.max(np.abs(step)) < 1e-8:
            break
    return [float(v) for v in b]


def xg(s: Dict[str, Any], coef: List[float]) -> float:
    if s.get("en"):
        return 0.0          # empty net: not a goaltending or shot-quality event; left out
    z = sum(c * f for c, f in zip(coef, features(s)))
    return 1 / (1 + math.exp(-max(min(z, 30), -30)))


def summarize(g: Dict[str, Any], coef: List[float]) -> Dict[str, Any]:
    """One stored row per game: team xG for (all situations / 5-on-5), unblocked attempts,
    non-empty-net goals, and each goalie's xG faced vs goals allowed."""
    out = {k: g[k] for k in ("nhl_id", "date", "game_type", "home", "away", "home_score", "away_score")}
    tot = {side: {"xg": 0.0, "xg5": 0.0, "att": 0, "g": 0} for side in ("home", "away")}
    goalies: Dict[str, Dict[str, float]] = defaultdict(lambda: {"xga": 0.0, "ga": 0, "att": 0, "side": ""})
    for s in g["shots"]:
        if s["en"]:
            continue
        side = "home" if s["home"] else "away"
        v = xg(s, coef)
        tot[side]["xg"] += v
        tot[side]["att"] += 1
        tot[side]["g"] += s["goal"]
        if s["ev5"]:
            tot[side]["xg5"] += v
        if s.get("goalie"):
            r = goalies[str(s["goalie"])]
            r["xga"] += v
            r["ga"] += s["goal"]
            r["att"] += 1
            r["side"] = "away" if s["home"] else "home"
    for side in ("home", "away"):
        out[f"{side}_xg"] = round(tot[side]["xg"], 3)
        out[f"{side}_xg5"] = round(tot[side]["xg5"], 3)
        out[f"{side}_att"] = tot[side]["att"]
        out[f"{side}_g"] = tot[side]["g"]
    out["goalies"] = {k: {"xga": round(v["xga"], 3), "ga": v["ga"], "att": v["att"], "side": v["side"]}
                      for k, v in goalies.items()}
    return out


# ------------------------------------------------------------- storage ----
def _load(p: str, default):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def load_model() -> Optional[List[float]]:
    m = _load(MODEL_PATH, {})
    return m.get("coef") or None


def load_games() -> Dict[str, Any]:
    return _load(GAMES_PATH, {"games": {}})


def save_games(doc: Dict[str, Any]) -> None:
    doc["generated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    doc["n_games"] = len(doc.get("games") or {})
    doc["source"] = "api-web.nhle.com gamecenter play-by-play; xG model data/nhl_xg_model.json"
    with open(GAMES_PATH, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=0)


def fetch_pbp(gid) -> Optional[Dict[str, Any]]:
    from nhl_goalies import _get
    return _get(f"{API}/gamecenter/{gid}/play-by-play")


def grow(days: int = 5, workers: int = 6) -> int:
    """Add the last `days` days of finished games (ids from the goalie store, already grown
    by nhl_goalies.grow). Network failure or no model = 0."""
    coef = load_model()
    if not coef:
        return 0
    try:
        import nhl_goalies as ng
        from concurrent.futures import ThreadPoolExecutor
        doc = load_games()
        have = doc.setdefault("games", {})
        since = (dt.date.today() - dt.timedelta(days=days + 1)).isoformat()
        todo = [gid for gid, g in (ng.load().get("games") or {}).items()
                if gid not in have and (g.get("date") or "") >= since]
        n = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for g in ex.map(lambda i: parse_pbp(fetch_pbp(i) or {}), todo):
                if g and g["shots"]:
                    have[str(g["nhl_id"])] = summarize(g, coef)
                    n += 1
        if n:
            save_games(doc)
        return n
    except Exception:
        return 0


def ordered(doc: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    doc = doc or load_games()
    return sorted((doc.get("games") or {}).values(), key=lambda g: (g["date"], g["nhl_id"]))


# ------------------------------------------------------------ features ----
class XgState:
    """Walk-forward team xG form + goalie GSAx. Ask before observing a game."""

    def __init__(self, alpha: float = XG_ALPHA):
        self.alpha = alpha
        self.diff = defaultdict(float)      # EWMA of (xGF - xGA), all situations
        self.diff5 = defaultdict(float)     # EWMA at 5-on-5
        self.xga = defaultdict(float)
        self.ga = defaultdict(float)

    def q(self, gid) -> float:
        """GSAx per game-equivalent of xG faced, shrunk: (xGA - GA) / (xGA + prior), a
        fraction of the xG a goalie faces that he takes away (+ = better)."""
        k = str(gid) if gid is not None else None
        if not k:
            return 0.0
        return (self.xga[k] - self.ga[k]) / (self.xga[k] + GOALIE_PRIOR_XGA)

    def team_xg(self, home: str, away: str, five: bool = False) -> float:
        d = self.diff5 if five else self.diff
        return d[home] - d[away]

    def observe(self, g: Dict[str, Any]) -> None:
        a = self.alpha
        h, w = g["home"], g["away"]
        dd = g["home_xg"] - g["away_xg"]
        d5 = g["home_xg5"] - g["away_xg5"]
        self.diff[h] = (1 - a) * self.diff[h] + a * dd
        self.diff[w] = (1 - a) * self.diff[w] - a * dd
        self.diff5[h] = (1 - a) * self.diff5[h] + a * d5
        self.diff5[w] = (1 - a) * self.diff5[w] - a * d5
        for gid, r in (g.get("goalies") or {}).items():
            self.xga[gid] += r["xga"]
            self.ga[gid] += r["ga"]


def gsax_side(xs: "XgState", gs: Any, team: str, date: str, per_game: float,
              starter=None, expected=None, expected_p: Optional[float] = None) -> Dict[str, float]:
    """Goalie edge in goals for one side: (q(goalie) - the team's last-20-starts average q) x the
    league's xG faced per team-game. `proj` uses GoalieState's primary / backup / P(start) (or
    ESPN's Expected goalie at expected_p, as the desk does), `known` the actual starter."""
    base_ids = list(gs.starts[team])
    if not base_ids:
        return {"proj": 0.0, "known": 0.0}
    base = sum(xs.q(i) for i in base_ids) / len(base_ids)

    def e(gid):
        return (xs.q(gid) - base) * per_game if gid is not None else -base * per_game

    prim, backup, share = gs._primary_backup(team)
    pp = gs.p_primary(share, gs.b2b(team, date))
    if expected is not None:
        if expected != prim:
            prim, backup = expected, (prim if prim is not None else backup)
        if expected_p is not None:
            pp = expected_p
    if prim is None:
        proj = 0.0
    elif backup is None:
        proj = e(prim)
    else:
        proj = pp * e(prim) + (1 - pp) * e(backup)
    return {"proj": proj, "known": e(starter) if starter is not None else 0.0}


def history_features(xg_games: List[Dict[str, Any]], goalie_games: List[Dict[str, Any]],
                     alpha: float = XG_ALPHA) -> Tuple[Dict[Tuple[str, str, str], Dict[str, float]], XgState, Any]:
    """Pre-game xG features keyed (date, away, home) for every game in the goalie store:
      xg      home-minus-away EWMA xG differential (goals per game)
      xg5     the same at 5-on-5
      gsax_proj / gsax_known  home-minus-away goalie edge in goals (gsax_side).
    The goalie store drives the order and the starter identities; xG rows join by NHL id.
    The returned XgState carries `per_game` (league xG faced per team-game) for live use."""
    import nhl_goalies as ng
    by_id = {str(g["nhl_id"]): g for g in xg_games}
    gs = ng.GoalieState()
    xs = XgState(alpha)
    lg_xga, lg_n = 0.0, 0
    out = {}
    for g in goalie_games:
        k = (g["date"], g["away"], g["home"])
        row = by_id.get(str(g["nhl_id"]))
        per_game = (lg_xga / lg_n) if lg_n > 200 else 2.9
        f = {"xg": xs.team_xg(g["home"], g["away"]), "xg5": xs.team_xg(g["home"], g["away"], True),
             "has_xg": int(row is not None)}
        hs = gsax_side(xs, gs, g["home"], g["date"], per_game, starter=ng.starter_of(g, "home"))
        as_ = gsax_side(xs, gs, g["away"], g["date"], per_game, starter=ng.starter_of(g, "away"))
        f["gsax_proj"] = hs["proj"] - as_["proj"]
        f["gsax_known"] = hs["known"] - as_["known"]
        out[k] = f
        gs.observe(g)
        if row is not None:
            xs.observe(row)
            lg_xga += row["home_xg"] + row["away_xg"]
            lg_n += 2
    xs.per_game = (lg_xga / lg_n) if lg_n > 200 else 2.9
    return out, xs, gs
