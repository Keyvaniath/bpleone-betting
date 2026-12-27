"""
EdgeStat -- NBA team-by-team scoring projections (study + the projection the NBA team pick programs use).

Why this exists
---------------
nba_pace_adjusted.py keys its 2024-25 pace / ORtg / DRtg table by three-letter codes ("BOS"),
but data/nba_state.json names teams in full ("BOSTON CELTICS"). Every lookup misses and falls
back to the league default, so every team in every game is projected at
LEAGUE_PACE * LEAGUE_ORTG / 100 = 99.5 * 115.8 / 100 = 115.2 points. nba_team_alts_props.py then
offers the alt line projection - 5.5 = 109.7 for both teams and its picker always keeps the home
side (first in loop order, p = 0.691), which is the ledger's "nba_alts_home_total_over_109.7".
This module builds a real team-by-team projection and back-tests it against that flat number,
the static 2024-25 table nba_team_total_props.py uses, and DraftKings closing lines.

Method (fixed before any held-out game was looked at)
-----------------------------------------------------
Each team-game is one observation:  points = L + off[team] + def[opp] + (+h home / -h away).
  * L    league average team points this season so far, pulled toward last season's average
         with a weight of LEAGUE_PRIOR_OBS team-games.
  * off/def  ridge estimates (a few Gauss-Seidel passes) from this season's finished games,
         optionally down-weighted by age (half-life in days), shrunk toward carry * last season's
         end-of-season rating with a weight of k games.
  * h    home edge per side, from the 2025-26 regular season (training data) and then frozen.
Only games on ET dates strictly BEFORE the game's date are used (no same-day games, no leakage).
No pace term: the repo has no possession history before 11/29, so points per game carry pace.

The three knobs (k, half-life, carry) are picked by mean absolute error on the TRAINING window
only: the whole 2025-26 season plus 2026-27 games through TRAIN_END. Games after TRAIN_END are
held out and are scored once, never used to choose anything.

Output: data/nba_team_projections.json (read by nba-projections.html).
(2026-12-27, branch feature/nba-picks-on-projections) The pick programs nba_pace_adjusted.py,
nba_team_alts_props.py and nba_team_total_props.py project NEW picks with Projector below (fixed
PICK_PARAMS, games before the slate's ET date only). daily-pipeline.yml runs this module first.
Grading and past ledger entries are untouched. python/nba_picks_replay.py replays the held-out days.
"""
from __future__ import annotations

import datetime as dt
import itertools
import json
import os
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data")
OUT = os.path.join(DATA_DIR, "nba_team_projections.json")

NBA_TEAMS = {"ATL", "BKN", "BOS", "CHA", "CHI", "CLE", "DAL", "DEN", "DET", "GS", "HOU", "IND", "LAC",
             "LAL", "MEM", "MIA", "MIL", "MIN", "NO", "NY", "OKC", "ORL", "PHI", "PHX", "POR", "SA",
             "SAC", "TOR", "UTAH", "WSH"}
# ESPN codes -> the three-letter codes the old static tables use
TO_STATIC = {"GS": "GSW", "NY": "NYK", "NO": "NOP", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}

CURRENT_SEASON = 2027              # ESPN season label for 2026-27
TRAIN_END = "2026-11-30"           # last ET date used to choose the knobs; later games are held out
LEAGUE_PRIOR_OBS = 200.0           # weight (team-games) of last season's league average in L
OLD_ALT_OFFSET = 5.5               # nba_team_alts_props: line = projection - 5.5, p_over = 0.691
OLD_ALT_P = 0.691
CLOSE_STALE_MIN = 60               # same standard as all_picks_tracker / game_lines_desk
N_PASSES = 8

GRID = {"k": (4.0, 8.0, 16.0), "half_life_days": (None, 30.0, 60.0), "carry": (0.4, 0.7)}

# (2026-12-27) The knobs the training window chose (select_params, train through TRAIN_END). The pick
# programs use these FIXED values, so a pick never depends on a re-selection. A test checks that
# select_params on the committed finals still returns exactly these.
PICK_PARAMS = {"k": 4.0, "half_life_days": 30.0, "carry": 0.7}

# Full team names (as data/nba_state.json writes them) -> the ESPN codes game_finals_nba.json uses.
FULL_NAME_TO_CODE = {
    "atlanta hawks": "ATL", "brooklyn nets": "BKN", "boston celtics": "BOS", "charlotte hornets": "CHA",
    "chicago bulls": "CHI", "cleveland cavaliers": "CLE", "dallas mavericks": "DAL", "denver nuggets": "DEN",
    "detroit pistons": "DET", "golden state warriors": "GS", "houston rockets": "HOU", "indiana pacers": "IND",
    "la clippers": "LAC", "los angeles clippers": "LAC", "los angeles lakers": "LAL", "memphis grizzlies": "MEM",
    "miami heat": "MIA", "milwaukee bucks": "MIL", "minnesota timberwolves": "MIN",
    "new orleans pelicans": "NO", "new york knicks": "NY", "oklahoma city thunder": "OKC",
    "orlando magic": "ORL", "philadelphia 76ers": "PHI", "phoenix suns": "PHX",
    "portland trail blazers": "POR", "sacramento kings": "SAC", "san antonio spurs": "SA",
    "toronto raptors": "TOR", "utah jazz": "UTAH", "washington wizards": "WSH",
}
CODE_TO_FULL = {}
for _n, _c in FULL_NAME_TO_CODE.items():
    CODE_TO_FULL.setdefault(_c, " ".join(w.capitalize() for w in _n.split()).replace("La ", "LA "))
FROM_STATIC = {v: k for k, v in TO_STATIC.items()}


def team_code(name: Optional[str]) -> Optional[str]:
    """A full name ('Boston Celtics', 'LA Clippers'), an ESPN code ('GS') or an old static code ('GSW')
    -> the ESPN code, or None when the name is not an NBA team (never a guess)."""
    s = str(name or "").strip()
    if not s:
        return None
    if s.lower() in FULL_NAME_TO_CODE:
        return FULL_NAME_TO_CODE[s.lower()]
    u = s.upper()
    if u in NBA_TEAMS:
        return u
    return FROM_STATIC.get(u)

try:  # the old flat number, read from the module that produces it
    import nba_pace_adjusted as _npa
    FLAT_TEAM = round(_npa.LEAGUE_PACE * _npa.LEAGUE_ORTG / 100, 1)
    PRIOR_LEAGUE_2025 = _npa.LEAGUE_PACE * _npa.LEAGUE_ORTG / 100
except Exception:  # pragma: no cover
    FLAT_TEAM = 115.2
    PRIOR_LEAGUE_2025 = 115.221


def _load(p: str) -> Any:
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return {}


def season_of(g: Dict[str, Any]) -> int:
    if g.get("season"):
        return int(g["season"])
    y, m = int(g["date"][:4]), int(g["date"][5:7])
    return y + 1 if m >= 9 else y


def load_finals(path: Optional[str] = None) -> List[Dict[str, Any]]:
    """NBA finals (regular season + playoffs), All-Star exhibitions and malformed rows dropped."""
    doc = _load(path or os.path.join(DATA_DIR, "game_finals_nba.json"))
    out = []
    for g in doc.get("games") or []:
        if g.get("home") not in NBA_TEAMS or g.get("away") not in NBA_TEAMS or g.get("neutral"):
            continue
        if g.get("home_score") is None or g.get("away_score") is None or not g.get("date"):
            continue
        out.append({"date": g["date"], "season": season_of(g), "stype": g.get("season_type"),
                    "home": g["home"], "away": g["away"], "hs": int(g["home_score"]), "as": int(g["away_score"])})
    out.sort(key=lambda g: (g["date"], g["home"]))
    return out


# ----------------------------------------------------------------- ratings ----
class Ratings:
    def __init__(self, L: float, off: Dict[str, float], de: Dict[str, float], h: float):
        self.L, self.off, self.de, self.h = L, off, de, h

    def project(self, home: str, away: str) -> Tuple[float, float]:
        hp = self.L + self.off.get(home, 0.0) + self.de.get(away, 0.0) + self.h
        ap = self.L + self.off.get(away, 0.0) + self.de.get(home, 0.0) - self.h
        return hp, ap


TEAMS = sorted(NBA_TEAMS)
IDX = {t: i for i, t in enumerate(TEAMS)}


def fit(games: List[Dict[str, Any]], as_of: str, prior: Optional[Ratings], L_prior: float, h: float,
        k: float, half_life_days: Optional[float], carry: float) -> Ratings:
    """Ratings from `games` (all must be dated before `as_of`); prior ratings shrunk by `carry`."""
    n = len(TEAMS)
    po = np.array([(prior.off.get(t, 0.0) if prior else 0.0) * carry for t in TEAMS])
    pd_ = np.array([(prior.de.get(t, 0.0) if prior else 0.0) * carry for t in TEAMS])
    if not games:
        return Ratings(L_prior, dict(zip(TEAMS, po)), dict(zip(TEAMS, pd_)), h)
    a = dt.date.fromisoformat(as_of)
    oi, di, y, s, w = [], [], [], [], []
    for g in games:
        assert g["date"] < as_of, "leak: a game on or after the projection date"
        age = (a - dt.date.fromisoformat(g["date"])).days
        wt = 1.0 if not half_life_days else 0.5 ** (age / half_life_days)
        oi += [IDX[g["home"]], IDX[g["away"]]]
        di += [IDX[g["away"]], IDX[g["home"]]]
        y += [g["hs"], g["as"]]
        s += [1.0, -1.0]
        w += [wt, wt]
    oi, di, y, s, w = map(np.array, (oi, di, y, s, w))
    L = float((np.sum(w * y) + LEAGUE_PRIOR_OBS * L_prior) / (np.sum(w) + LEAGUE_PRIOR_OBS))
    wo = np.bincount(oi, w, n)
    wd = np.bincount(di, w, n)
    o, d = po.copy(), pd_.copy()
    for _ in range(N_PASSES):
        o = (np.bincount(oi, w * (y - L - d[di] - s * h), n) + k * po) / (wo + k)
        d = (np.bincount(di, w * (y - L - o[oi] - s * h), n) + k * pd_) / (wd + k)
    return Ratings(L, dict(zip(TEAMS, o)), dict(zip(TEAMS, d)), h)


def home_edge(games: List[Dict[str, Any]]) -> float:
    reg = [g for g in games if g["stype"] == 2]
    return float(np.mean([g["hs"] - g["as"] for g in reg]) / 2) if reg else 1.25


def walk_forward(finals: List[Dict[str, Any]], season: int, prior: Optional[Ratings], L_prior: float,
                 h: float, k: float, hl: Optional[float], carry: float,
                 until: Optional[str] = None) -> List[Dict[str, Any]]:
    """Project every game of `season` (through `until`) from that season's games on earlier dates."""
    sg = [g for g in finals if g["season"] == season]
    out = []
    for date in sorted({g["date"] for g in sg}):
        if until and date > until:
            break
        r = fit([g for g in sg if g["date"] < date], date, prior, L_prior, h, k, hl, carry)
        for g in sg:
            if g["date"] == date:
                hp, ap = r.project(g["home"], g["away"])
                out.append({**g, "new_h": hp, "new_a": ap})
    return out


def season_end(finals: List[Dict[str, Any]], season: int, h: float, k: float, hl: Optional[float],
               L_prior: float) -> Tuple[Ratings, float]:
    sg = [g for g in finals if g["season"] == season]
    last = (dt.date.fromisoformat(max(g["date"] for g in sg)) + dt.timedelta(days=1)).isoformat()
    r = fit(sg, last, None, L_prior, h, k, hl, 0.0)
    reg = [g for g in sg if g["stype"] == 2]
    L_season = float(np.mean([v for g in reg for v in (g["hs"], g["as"])]))
    return r, L_season


def _mae(rows: List[Dict[str, Any]]) -> float:
    e = [abs(r["new_h"] - r["hs"]) for r in rows] + [abs(r["new_a"] - r["as"]) for r in rows]
    return float(np.mean(e)) if e else float("nan")


def select_params(finals: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Choose (k, half-life, carry) on the training window ONLY (2025-26 + 2026-27 through TRAIN_END)."""
    prev = CURRENT_SEASON - 1
    h = home_edge([g for g in finals if g["season"] == prev])
    grid_out = []
    cache_prev: Dict[Tuple[float, Optional[float]], Tuple[List, Ratings, float]] = {}
    for k, hl, carry in itertools.product(GRID["k"], GRID["half_life_days"], GRID["carry"]):
        if (k, hl) not in cache_prev:
            rows_prev = walk_forward(finals, prev, None, PRIOR_LEAGUE_2025, h, k, hl, 0.0)
            end, L_prev = season_end(finals, prev, h, k, hl, PRIOR_LEAGUE_2025)
            cache_prev[(k, hl)] = (rows_prev, end, L_prev)
        rows_prev, end, L_prev = cache_prev[(k, hl)]
        rows_cur = walk_forward(finals, CURRENT_SEASON, end, L_prev, h, k, hl, carry, until=TRAIN_END)
        grid_out.append({"k": k, "half_life_days": hl, "carry": carry,
                         "train_mae_team": round(_mae(rows_prev + rows_cur), 3),
                         "n_train_games": len(rows_prev) + len(rows_cur)})
    best = min(grid_out, key=lambda g: g["train_mae_team"])
    return {"home_edge_per_side": round(h, 3), "best": best, "grid": grid_out}


# ------------------------------------------------------------------ lines -----
def _et_date(iso_utc: str) -> str:
    t = dt.datetime.fromisoformat(str(iso_utc).replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        return t.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    except Exception:  # pragma: no cover - no tz database: EST is right for Nov-Mar
        return (t - dt.timedelta(hours=5)).date().isoformat()


def implied_team_totals(total: Optional[float], home_spread: Optional[float]) -> Optional[Tuple[float, float]]:
    """DK game total + home spread (negative = home favoured) -> (home, away) implied team points."""
    if total is None or home_spread is None:
        return None
    return total / 2 - home_spread / 2, total / 2 + home_spread / 2


def real_close(ev: Dict[str, Any]) -> bool:
    try:
        st = dt.datetime.fromisoformat(str(ev.get("commence")).replace("Z", "+00:00"))
        at = dt.datetime.fromisoformat(str((ev.get("close") or {}).get("at")).replace("Z", "+00:00"))
        st = st if st.tzinfo else st.replace(tzinfo=dt.timezone.utc)
        at = at if at.tzinfo else at.replace(tzinfo=dt.timezone.utc)
        return (st - at).total_seconds() / 60 <= CLOSE_STALE_MIN
    except Exception:
        return False


def close_lines(path: Optional[str] = None) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    ev = (_load(path or os.path.join(DATA_DIR, "dk_lines_nba.json")).get("events") or {})
    out = {}
    for e in ev.values():
        c = e.get("close") or {}
        it = implied_team_totals(c.get("total"), c.get("spread"))
        if not it or not e.get("commence"):
            continue
        out[(_et_date(e["commence"]), e.get("home"), e.get("away"))] = {
            "home_tt": it[0], "away_tt": it[1], "total": c.get("total"), "real_close": real_close(e)}
    return out


# ------------------------------------------------------ projector for picks ----
class Projector:
    """Team points for the pick programs (2026-12-27): the same model as the study, with the fixed
    PICK_PARAMS. A game on ET date D is projected from finished games on dates strictly before D only
    (fit() refuses anything else), so a pick made on D never sees D's results."""

    def __init__(self, finals: Optional[List[Dict[str, Any]]] = None, params: Optional[Dict[str, Any]] = None):
        self.finals = finals if finals is not None else load_finals()
        self.p = dict(params or PICK_PARAMS)
        prev = CURRENT_SEASON - 1
        self.h = home_edge([g for g in self.finals if g["season"] == prev])
        if any(g["season"] == prev for g in self.finals):
            self.prior, self.L_prior = season_end(self.finals, prev, self.h, self.p["k"],
                                                  self.p["half_life_days"], PRIOR_LEAGUE_2025)
        else:  # no last-season games at all: league prior only
            self.prior, self.L_prior = None, PRIOR_LEAGUE_2025
        self._cache: Dict[str, Ratings] = {}

    def ratings_for(self, et_date: str) -> Ratings:
        if et_date not in self._cache:
            cur = [g for g in self.finals if g["season"] == CURRENT_SEASON and g["date"] < et_date]
            self._cache[et_date] = fit(cur, et_date, self.prior, self.L_prior, self.h, self.p["k"],
                                       self.p["half_life_days"], self.p["carry"])
        return self._cache[et_date]

    def n_games_before(self, et_date: str) -> int:
        return sum(1 for g in self.finals if g["season"] == CURRENT_SEASON and g["date"] < et_date)

    def project(self, home: Optional[str], away: Optional[str], et_date: str) -> Optional[Tuple[float, float]]:
        """(home points, away points) or None when either team is not recognised."""
        hc, ac = team_code(home), team_code(away)
        if not hc or not ac or hc == ac:
            return None
        hp, ap = self.ratings_for(et_date).project(hc, ac)
        return float(hp), float(ap)


def game_et_date(g: Dict[str, Any], default: Optional[str] = None) -> str:
    """ET date of a slate row ('date' / 'commence_time' in UTC ISO), else `default`, else today ET."""
    for k in ("date", "commence_time", "commence", "start_time"):
        v = g.get(k)
        if v and len(str(v)) > 10:
            try:
                return _et_date(str(v))
            except Exception:
                pass
        elif v and len(str(v)) == 10:
            return str(v)
    if default:
        return default
    return _et_date(dt.datetime.now(dt.timezone.utc).isoformat())


# --------------------------------------------------------------- baselines ----
def static_projection(home: str, away: str) -> Tuple[float, float]:
    """What nba_team_total_props.py (the nba_tt picks) projects: 2024-25 static table, no home edge."""
    import nba_team_total_props as tt
    h, a = TO_STATIC.get(home, home), TO_STATIC.get(away, away)
    pace = (tt.TEAM_PACE.get(h, tt.LEAGUE_PACE) + tt.TEAM_PACE.get(a, tt.LEAGUE_PACE)) / 2
    return tt._project_team(h, a, pace), tt._project_team(a, h, pace)


# ------------------------------------------------------------------ scoring ---
def _stats(pred: List[float], act: List[float]) -> Dict[str, Any]:
    if not pred:
        return {"n": 0, "mae": None, "bias": None}
    p, a = np.array(pred), np.array(act)
    return {"n": int(len(p)), "mae": round(float(np.mean(np.abs(p - a))), 2),
            "bias": round(float(np.mean(p - a)), 2)}


def score(rows: List[Dict[str, Any]], only_with_close: bool = False) -> Dict[str, Any]:
    rows = [r for r in rows if (r.get("close") or {}).get("real_close")] if only_with_close else rows
    out: Dict[str, Any] = {"n_games": len(rows)}
    for name, hk, ak in (("flat", "flat_h", "flat_a"), ("static", "st_h", "st_a"), ("new", "new_h", "new_a")):
        out[name] = {"team": _stats([r[hk] for r in rows] + [r[ak] for r in rows],
                                    [r["hs"] for r in rows] + [r["as"] for r in rows]),
                     "game": _stats([r[hk] + r[ak] for r in rows], [r["hs"] + r["as"] for r in rows]),
                     "home": _stats([r[hk] for r in rows], [r["hs"] for r in rows])}
    cl = [r for r in rows if (r.get("close") or {}).get("real_close")]
    out["close"] = {"team": _stats([r["close"]["home_tt"] for r in cl] + [r["close"]["away_tt"] for r in cl],
                                   [r["hs"] for r in cl] + [r["as"] for r in cl]),
                    "game": _stats([r["close"]["total"] for r in cl], [r["hs"] + r["as"] for r in cl]),
                    "home": _stats([r["close"]["home_tt"] for r in cl], [r["hs"] for r in cl])}
    return out


def paired_gap(rows: List[Dict[str, Any]], a: Tuple[str, str], b: Tuple[str, str], n_boot: int = 2000,
               seed: int = 7) -> Dict[str, Any]:
    """Team-points MAE of method a minus method b on the same games, with a 90% game-level bootstrap range."""
    rows = [r for r in rows if all(r.get(k) is not None for k in a + b)]
    if not rows:
        return {"n_games": 0, "gap": None, "ci90": None}
    ea = np.array([abs(r[a[0]] - r["hs"]) + abs(r[a[1]] - r["as"]) for r in rows]) / 2
    eb = np.array([abs(r[b[0]] - r["hs"]) + abs(r[b[1]] - r["as"]) for r in rows]) / 2
    d = ea - eb
    rng = np.random.default_rng(seed)
    boots = [float(np.mean(d[rng.integers(0, len(d), len(d))])) for _ in range(n_boot)]
    return {"n_games": len(rows), "gap": round(float(np.mean(d)), 2),
            "ci90": [round(float(np.percentile(boots, 5)), 2), round(float(np.percentile(boots, 95)), 2)]}


def rule_check(rows: List[Dict[str, Any]], key_h: str) -> Dict[str, Any]:
    """The alt picker's rule (home over projection - 5.5, claimed p 0.691) with a given projection."""
    hits = [r["hs"] > r[key_h] - OLD_ALT_OFFSET for r in rows if r.get(key_h) is not None]
    return {"n": len(hits), "hit_rate": round(float(np.mean(hits)), 3) if hits else None, "claimed": OLD_ALT_P}


def ledger_109(rows: List[Dict[str, Any]], ledger_paths: Optional[List[str]] = None) -> Dict[str, Any]:
    """The settled 109.7 home-over picks, split by what the new projection said for that home team."""
    paths = ledger_paths or [os.path.join(DATA_DIR, "all_picks_ledger.json"),
                             os.path.join(DATA_DIR, "ledger_archive.json")]
    picks, seen = [], set()
    for p in paths:
        for x in (_load(p).get("picks") or []):
            if str(x.get("source", "")).startswith("nba_alts_home_total_over") and x.get("pick_id") not in seen:
                seen.add(x.get("pick_id"))
                picks.append(x)
    by_game = {(r["date"], r["home"]): r for r in rows}
    bands = [("under 110", None, 110.0), ("110 to 115", 110.0, 115.0), ("115 to 120", 115.0, 120.0),
             ("120 or more", 120.0, None)]
    acc = {b[0]: {"n": 0, "won": 0, "lost": 0, "units": 0.0} for b in bands}
    hold = {b[0]: {"n": 0, "won": 0, "lost": 0, "units": 0.0} for b in bands}
    unmatched = 0
    settled = [x for x in picks if x.get("settled") and not x.get("voided") and x.get("result") in ("won", "lost")]
    for x in settled:
        fs = str((x.get("outcome") or {}).get("final_score") or "")
        try:
            home = fs.split(" @ ")[1].rsplit(" ", 1)[0].strip()
        except Exception:
            home = ""
        # the game's own date is in the grader's verify line ("... on 2026-10-30"); the pick date can be a day later
        vd = str((x.get("outcome") or {}).get("verify") or "").rsplit(" on ", 1)
        gdate = vd[1][:10] if len(vd) == 2 and len(vd[1]) >= 10 else x.get("date")
        r = by_game.get((gdate, home)) or by_game.get((x.get("date"), home))
        if not r:
            unmatched += 1
            continue
        for name, lo, hi in bands:
            if (lo is None or r["new_h"] >= lo) and (hi is None or r["new_h"] < hi):
                for a in (acc[name], hold[name]) if r["date"] > TRAIN_END else (acc[name],):
                    a["n"] += 1
                    a["won" if x["result"] == "won" else "lost"] += 1
                    a["units"] += float(x.get("payout_units") or 0)
    for a in list(acc.values()) + list(hold.values()):
        a["units"] = round(a["units"], 2)
        a["hit_rate"] = round(a["won"] / a["n"], 3) if a["n"] else None
    return {"n_picks": len(picks), "n_settled": len(settled), "n_unmatched": unmatched,
            "holdout_bands": [{"band": b[0], **hold[b[0]]} for b in bands],
            "first_date": min((x.get("date") or "9" for x in picks), default=None),
            "last_date": max((x.get("date") or "" for x in picks), default=None),
            "lines": sorted({x.get("market") for x in picks}),
            "bands": [{"band": b[0], **acc[b[0]]} for b in bands]}


# ------------------------------------------------------------------- slate ----
def slate(finals: List[Dict[str, Any]], prior: Ratings, L_prior: float, h: float, p: Dict[str, Any],
          odds_path: Optional[str] = None) -> Dict[str, Any]:
    odds = _load(odds_path or os.path.join(DATA_DIR, "espn_odds.json"))
    games = [g for g in (list(odds.get("games") or []) + list(odds.get("games_next_day") or []))
             if g.get("sport") == "NBA" and g.get("status") == "pre" and g.get("commence_time")]
    seen, uniq = set(), []
    for g in games:
        if str(g.get("event_id")) not in seen:
            seen.add(str(g.get("event_id")))
            uniq.append(g)
    if not uniq:
        return {"date": None, "games": []}
    day = min(_et_date(g["commence_time"]) for g in uniq)
    cur = [g for g in finals if g["season"] == CURRENT_SEASON and g["date"] < day]
    r = fit(cur, day, prior, L_prior, h, p["k"], p["half_life_days"], p["carry"])
    out = []
    for g in sorted(uniq, key=lambda g: g["commence_time"]):
        if _et_date(g["commence_time"]) != day or g.get("home") not in NBA_TEAMS or g.get("away") not in NBA_TEAMS:
            continue
        hp, ap = r.project(g["home"], g["away"])
        sh, sa = static_projection(g["home"], g["away"])
        m = g.get("market") or {}
        it = implied_team_totals(m.get("total"), m.get("spread"))
        out.append({"matchup": f"{g['away']} @ {g['home']}", "home": g["home"], "away": g["away"],
                    "commence": g["commence_time"],
                    "new_home": round(hp, 1), "new_away": round(ap, 1), "new_total": round(hp + ap, 1),
                    "flat_home": FLAT_TEAM, "flat_away": FLAT_TEAM, "flat_total": round(2 * FLAT_TEAM, 1),
                    "static_home": round(sh, 1), "static_away": round(sa, 1),
                    "line_home": round(it[0], 1) if it else None, "line_away": round(it[1], 1) if it else None,
                    "line_total": m.get("total"), "line_spread_home": m.get("spread"),
                    "old_alt_line_home": round(FLAT_TEAM - OLD_ALT_OFFSET, 1),
                    "new_alt_line_home": round(hp - OLD_ALT_OFFSET, 1)})
    return {"date": day, "line_observed_at": odds.get("generated_at"), "n_finals_used": len(cur), "games": out}


# --------------------------------------------------------------------- run ----
def build(finals: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    finals = finals if finals is not None else load_finals()
    sel = select_params(finals)
    p, h = sel["best"], sel["home_edge_per_side"]
    prev = CURRENT_SEASON - 1
    end, L_prev = season_end(finals, prev, h, p["k"], p["half_life_days"], PRIOR_LEAGUE_2025)
    rows = walk_forward(finals, CURRENT_SEASON, end, L_prev, h, p["k"], p["half_life_days"], p["carry"])
    cl = close_lines()
    for r in rows:
        r["flat_h"] = r["flat_a"] = FLAT_TEAM
        r["st_h"], r["st_a"] = static_projection(r["home"], r["away"])
        r["close"] = cl.get((r["date"], r["home"], r["away"]))
    for r in rows:
        c = r.get("close") or {}
        r["cl_h"], r["cl_a"] = (c["home_tt"], c["away_tt"]) if c.get("real_close") else (None, None)
    train = [r for r in rows if r["date"] <= TRAIN_END]
    hold = [r for r in rows if r["date"] > TRAIN_END]
    resid = [r["new_h"] - r["hs"] for r in train] + [r["new_a"] - r["as"] for r in train]
    out = {
        "generated_at": dt.datetime.now(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds"),
        "status": "used by the NBA team pick programs for new picks (Projector, fixed PICK_PARAMS)",
        "old_method": {
            "flat_team_points": FLAT_TEAM,
            "cause": ("nba_pace_adjusted.py looks teams up by 3-letter code (TEAM_PACE_ORTG['BOS']) but "
                      "nba_state.json names them in full ('BOSTON CELTICS'), so every team falls back to "
                      "league pace 99.5 x ORtg 115.8 / 100 = 115.2. Unchanged since the module was added "
                      "(2026-05-20); every committed nba_pace_adjusted.json checked (May 31, Oct 26, Nov 5, "
                      "Nov 20, Dec 5, Dec 20, Dec 27) is 115.2 for every team."),
            "alt_rule": "nba_team_alts_props.py: alt line = projection - 5.5 = 109.7, p_over = 0.691, home side kept",
        },
        "method": {
            "formula": "team points = L + off[team] + def[opponent] +/- home edge",
            "inputs": "data/game_finals_nba.json (ESPN finals, 2025-26 season onward); games on earlier ET dates only",
            "train_window": f"2025-26 season + 2026-27 through {TRAIN_END}",
            "holdout_window": f"2026-27 games after {TRAIN_END}",
            "league_prior_obs": LEAGUE_PRIOR_OBS,
            "home_edge_per_side": h,
            "params": {"k": p["k"], "half_life_days": p["half_life_days"], "carry": p["carry"]},
            "selection_grid": sel["grid"],
            "residual_sd_train": round(float(np.std(resid)), 2) if resid else None,
            "close_rule": f"DK close counted only if captured within {CLOSE_STALE_MIN} min of tip (repo standard)",
        },
        "backtest": {
            "train": score(train), "holdout": score(hold),
            "train_with_close": score(train, True), "holdout_with_close": score(hold, True),
            "gap_new_minus_flat": {"train": paired_gap(train, ("new_h", "new_a"), ("flat_h", "flat_a")),
                                   "holdout": paired_gap(hold, ("new_h", "new_a"), ("flat_h", "flat_a"))},
            "gap_new_minus_close": {"train": paired_gap(train, ("new_h", "new_a"), ("cl_h", "cl_a")),
                                    "holdout": paired_gap(hold, ("new_h", "new_a"), ("cl_h", "cl_a"))},
            "first_game": rows[0]["date"] if rows else None, "last_game": rows[-1]["date"] if rows else None,
        },
        "alt_rule_check": {
            "train": {"flat": rule_check(train, "flat_h"), "new": rule_check(train, "new_h"),
                      "close": rule_check([{**r, "c_h": r["close"]["home_tt"]} for r in train
                                           if (r.get("close") or {}).get("real_close")], "c_h")},
            "holdout": {"flat": rule_check(hold, "flat_h"), "new": rule_check(hold, "new_h"),
                        "close": rule_check([{**r, "c_h": r["close"]["home_tt"]} for r in hold
                                             if (r.get("close") or {}).get("real_close")], "c_h")},
            "ledger_109_by_new_projection": ledger_109(rows),
        },
        "slate": slate(finals, end, L_prev, h, p),
        "games": [{"date": r["date"], "home": r["home"], "away": r["away"], "hs": r["hs"], "as": r["as"],
                   "new_h": round(r["new_h"], 1), "new_a": round(r["new_a"], 1),
                   "st_h": round(r["st_h"], 1), "st_a": round(r["st_a"], 1),
                   "close_h": round(r["close"]["home_tt"], 1) if (r.get("close") or {}).get("real_close") else None,
                   "close_a": round(r["close"]["away_tt"], 1) if (r.get("close") or {}).get("real_close") else None,
                   "holdout": r["date"] > TRAIN_END} for r in rows],
    }
    return out


def run() -> Dict[str, Any]:
    out = build()
    with open(OUT, "w") as f:
        json.dump(out, f, indent=1)
    return out


if __name__ == "__main__":
    o = run()
    b = o["backtest"]["holdout"]
    print(f"[nba-proj] params {o['method']['params']}  holdout n={b['n_games']} "
          f"team MAE flat {b['flat']['team']['mae']} new {b['new']['team']['mae']} close {b['close']['team']['mae']} -> {OUT}")
