"""NHL xG study (pre-registered in docs/NHL-XG-STUDY.md, 2026-12-15).

Fits each variant on 2025-26 (Nov 1 -> season start) exactly as game_lines_desk.nhl_goalie_model
does, then runs the desk's own walk-forward backtest against this season's DraftKings closes.
Writes data/nhl_xg_study.json. Read-only for everything else.
Usage: python tools/nhl_xg_study.py
"""
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "python"))
import game_lines_desk as gld  # noqa: E402
import nhl_goalies as ng  # noqa: E402
import nhl_xg as nx  # noqa: E402

OUT = os.path.join(HERE, "..", "data", "nhl_xg_study.json")

VARIANTS = {
    "V0_current": lambda L, f, v: [L, f["shots"], f[f"goalie_{v}"], f["rest"], 1.0],
    "V1_xg_for_shots": lambda L, f, v: [L, f["xg"], f[f"goalie_{v}"], f["rest"], 1.0],
    "V2_xg_gsax_PRIMARY": lambda L, f, v: [L, f["xg"], f[f"gsax_{v}"], f["rest"], 1.0],
    "V3_all": lambda L, f, v: [L, f["shots"], f["xg"], f[f"goalie_{v}"], f[f"gsax_{v}"], f["rest"], 1.0],
}
KEYS = ("n", "logloss_market", "logloss_elo", "logloss_blend", "w_fitted", "logloss_gain_vs_market",
        "logloss_gain_ci90", "sim_in_sample", "sim_out_of_sample")


def main():
    today = dt.date.today()
    season_start = f"{gld._season_key('nhl', today.isoformat())}-09-01"
    finals = gld.load_finals("nhl")
    lines = gld._load(os.path.join(gld.DATA_DIR, "dk_lines_nhl.json"))
    lines = lines.get("events", lines) if isinstance(lines, dict) else lines
    params = gld.fit_params("nhl", finals, season_start)
    games = ng.ordered_games()
    feats, _ = ng.history_features(games)
    xfeats, _, _ = nx.history_features(nx.ordered(), games)
    for k, f in feats.items():
        f.update(xfeats.get(k, {"xg": 0.0, "xg5": 0.0, "gsax_proj": 0.0, "gsax_known": 0.0, "has_xg": 0}))
    pre = gld.pregame_elo("nhl", finals, params)
    last_start = f"{int(season_start[:4]) - 1}-11-01"
    cover = {"last_season_games_with_xg": 0, "last_season_games": 0, "this_season_games_with_xg": 0,
             "this_season_games": 0}
    for (d, a, h), f in feats.items():
        part = "this_season" if d >= season_start else ("last_season" if d >= last_start else None)
        if part:
            cover[f"{part}_games"] += 1
            cover[f"{part}_games_with_xg"] += f["has_xg"]
    out = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "season_start": season_start,
           "params": params, "coverage": cover, "variants": {}}
    for name, x_of in VARIANTS.items():
        res = {}
        for v in ("proj", "known"):
            rows = []
            for g in finals:
                k = (g["date"], g["away"], g["home"])
                if not (last_start <= g["date"] < season_start) or k not in feats or k not in pre \
                        or g["home_score"] == g["away_score"]:
                    continue
                y = 1.0 if g["home_score"] > g["away_score"] else 0.0
                rows.append((0.0, x_of(gld._logit(pre[k]), feats[k], v), y))
            beta = ng.fit_logit_offset(rows)

            def adj(k, beta=beta, v=v, x_of=x_of):
                if k not in feats or k not in pre or not beta:
                    return 0.0
                L = gld._logit(pre[k])
                return sum(b * x for b, x in zip(beta, x_of(L, feats[k], v))) - L

            bt = gld.backtest("nhl", finals, lines, params, adj=adj)
            fit_ll = sum(gld._ll(gld._sig(sum(b * x for b, x in zip(beta, xr))), y) for _, xr, y in rows) / len(rows)
            res[v] = {"beta": [round(b, 4) for b in beta], "fit_n": len(rows), "fit_logloss": round(fit_ll, 4),
                      **{kk: bt.get(kk) for kk in KEYS}}
        out["variants"][name] = res
        print(name, "known:", res["known"]["logloss_blend"], "vs DK", res["known"]["logloss_market"],
              "w", res["known"]["w_fitted"], "ci", res["known"]["logloss_gain_ci90"],
              "oos", res["known"]["sim_out_of_sample"], "| proj blend", res["proj"]["logloss_blend"], flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(cover))


if __name__ == "__main__":
    main()
