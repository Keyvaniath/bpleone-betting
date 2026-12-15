"""NBA lineup-strength study (pre-registered in docs/NBA-LINEUP-STUDY.md, 2026-12-15).

Fits each variant on 2025-26 (Nov 15 -> season start) exactly as game_lines_desk.nba_avail_model
does, then runs the desk's own walk-forward backtest against this season's DraftKings closes.
Writes data/nba_lineup_study.json. Read-only for everything else.
Usage: python tools/nba_lineup_study.py
"""
import datetime as dt
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "python"))
import game_lines_desk as gld  # noqa: E402
import nba_avail as na  # noqa: E402
import nhl_goalies as fitter  # noqa: E402  (shared offset-logistic fitter)

OUT = os.path.join(HERE, "..", "data", "nba_lineup_study.json")
VARIANTS = {
    "V0_current": lambda L, f: [L, f["avail"], f["rest"], 1.0],
    "V1_lineup_PRIMARY": lambda L, f: [L, f["lineup"], f["rest"], 1.0],
    "V2_both": lambda L, f: [L, f["lineup"], f["avail"], f["rest"], 1.0],
}
KEYS = ("n", "logloss_market", "logloss_elo", "logloss_blend", "w_fitted", "logloss_gain_vs_market",
        "logloss_gain_ci90", "sim_in_sample", "sim_out_of_sample")


def main():
    today = dt.date.today()
    season_start = f"{gld._season_key('nba', today.isoformat())}-09-01"
    finals = gld.load_finals("nba")
    lines = gld._load(os.path.join(gld.DATA_DIR, "dk_lines_nba.json"))
    lines = lines.get("events", lines) if isinstance(lines, dict) else lines
    params = gld.fit_params("nba", finals, season_start)
    feats, _ = na.history_features(na.ordered_games())
    pre = gld.pregame_elo("nba", finals, params)
    last_start = f"{int(season_start[:4]) - 1}-11-15"
    out = {"generated_at": dt.datetime.now().isoformat(timespec="seconds"), "season_start": season_start,
           "params": params, "variants": {}}
    for name, x_of in VARIANTS.items():
        rows = []
        for g in finals:
            k = (g["date"], g["away"], g["home"])
            if not (last_start <= g["date"] < season_start) or k not in feats or k not in pre \
                    or g["home_score"] == g["away_score"]:
                continue
            rows.append((0.0, x_of(gld._logit(pre[k]), feats[k]), 1.0 if g["home_score"] > g["away_score"] else 0.0))
        beta = fitter.fit_logit_offset(rows)

        def adj(k, beta=beta, x_of=x_of):
            if k not in feats or k not in pre or not beta:
                return 0.0
            L = gld._logit(pre[k])
            return sum(b * x for b, x in zip(beta, x_of(L, feats[k]))) - L

        bt = gld.backtest("nba", finals, lines, params, adj=adj)
        fit_ll = sum(gld._ll(gld._sig(sum(b * x for b, x in zip(beta, xr))), y) for _, xr, y in rows) / len(rows)
        out["variants"][name] = {"beta": [round(b, 4) for b in beta], "fit_n": len(rows),
                                 "fit_logloss": round(fit_ll, 4), **{kk: bt.get(kk) for kk in KEYS}}
        r = out["variants"][name]
        print(name, "fit", r["fit_logloss"], "elo+model", r["logloss_elo"], "blend", r["logloss_blend"],
              "vs DK", r["logloss_market"], "w", r["w_fitted"], "ci", r["logloss_gain_ci90"],
              "oos", r["sim_out_of_sample"], flush=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)


if __name__ == "__main__":
    main()
