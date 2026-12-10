"""Why do the NFL desk's live picks (16-23) trail its own backtest (51-43)? (2026-12-09)
read-only: python tools/live_vs_backtest.py

For every settled live desk pick, find the same game in the season's walk-forward backtest and ask what the
backtest did there: the same side, the other side, or no bet. The backtest prices the game at the DraftKings
close with the quarterback who actually started; the live pick was logged when the board first showed the edge.

Pre-registered reads (written before running):
  A. If most live picks are ALSO backtest picks on the same side, the two are the same bets and the gap is
     the games the backtest bet that the live desk never did (earlier weeks, or edges that only appeared late).
  B. If many live picks are games where the backtest would NOT bet or took the other side, the live process
     (projected quarterback, earlier price) is producing picks the model itself withdraws by kickoff. Those
     are the picks to stop: e.g. re-check every open pick at the close and void the withdrawn ones (a rule
     change, Brandon's call).
Either way the split is reported with its record; no rule changes here.
"""
import datetime as dt
import json
import os
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "python"))
os.chdir(os.path.join(ROOT, "python"))
import game_lines_desk as g    # noqa: E402


def implied(a):
    return 100 / (a + 100) if a > 0 else -a / (-a + 100)


def units(price, won):
    return ((price / 100) if price > 0 else (100 / -price)) if won else -1.0


def main(sport="nfl"):
    finals = g.load_finals(sport)
    lines = g._load(os.path.join(g.DATA_DIR, f"dk_lines_{sport}.json")).get("events") or {}
    season_start = f"{g._season_key(sport, dt.date.today().isoformat())}-08-01"
    params = g.fit_params(sport, finals, season_start)
    qm = g.nfl_qb_model(finals, params, season_start)
    bt = g.backtest(sport, finals, lines, params, adj=qm["adj"], keep_rows=True)
    rows, w = bt.get("_rows") or [], bt.get("w_fitted")
    by_game = {(r["date"], r["matchup"]): r for r in rows}

    L = json.load(open(os.path.join(g.DATA_DIR, "all_picks_ledger.json"), encoding="utf-8"))
    H = next(v for v in L.values() if isinstance(v, list) and v and isinstance(v[0], dict) and "market" in v[0])
    live = []
    for p in H:
        if p.get("voided") or not p.get("settled") or p.get("result") not in ("won", "lost"):
            continue
        if str(p.get("sport")).upper() != sport.upper():
            continue
        if not (({p.get("source")} | set(p.get("also_sources") or ())) & {"board_pick", "board_alpha"}):
            continue
        if p.get("board_grade") != "B":
            continue
        live.append(p)

    out = {"same side": [], "other side": [], "no bet at the close": [], "game not in the backtest": []}
    for p in live:
        price = p.get("board_price") if p.get("board_price") is not None else p.get("book_american")
        side = "home" if str(p.get("market", "")).upper().endswith("HOME") else "away"
        won = p["result"] == "won"
        r = by_game.get((str(p.get("date"))[:10], p.get("player_or_matchup")))
        rec = {"date": str(p.get("date"))[:10], "game": p.get("player_or_matchup"), "side": side, "price": price,
               "won": won, "u": units(price, won), "p_live": p.get("prob")}
        if not r:
            out["game not in the backtest"].append(rec)
            continue
        ph = g._sig(g._logit(r["p_mkt"]) + w * (g._logit(r["p_elo"]) - g._logit(r["p_mkt"])))
        bt_side = None
        for sd, pp, px in (("home", ph, r["ml_home"]), ("away", 1 - ph, r["ml_away"])):
            dd = g._dec(px)
            if dd and pp * dd - 1 >= g.MIN_EDGE:
                bt_side = sd
        rec["p_close_model"] = ph if side == "home" else 1 - ph
        rec["close_price"] = r["ml_home"] if side == "home" else r["ml_away"]
        key = "no bet at the close" if bt_side is None else ("same side" if bt_side == side else "other side")
        out[key].append(rec)

    print(f"{sport.upper()}: {len(live)} settled live desk picks vs the walk-forward backtest (w={w}, EV >= {g.MIN_EDGE:.0%} at the DK close)")
    print(f"{'what the backtest did':26} {'n':>3} {'W-L':>6} {'units':>7}   wins the logged prices imply   avg model prob: live -> at the close")
    for k, rs in out.items():
        if not rs:
            print(f"{k:26} {0:3d}")
            continue
        wn = sum(x["won"] for x in rs)
        pl = [x["p_live"] for x in rs if x.get("p_live")]
        pc = [x["p_close_model"] for x in rs if x.get("p_close_model") is not None]
        print(f"{k:26} {len(rs):3d} {wn:2d}-{len(rs) - wn:<3d} {sum(x['u'] for x in rs):+7.2f}   {sum(implied(x['price']) for x in rs):5.1f}"
              + (f"                          {sum(pl) / len(pl):.3f} -> {sum(pc) / len(pc):.3f}" if pl and pc else ""))
    for k in ("no bet at the close", "other side"):
        for x in out[k]:
            print(f"   {k:20} {x['date']} {x['game']:12} took {x['side']:4} {x['price']:+5.0f} (model {x['p_live'] or 0:.2f}) -> close {x['close_price']:+5.0f}, model at close {x['p_close_model']:.2f}  {'WON' if x['won'] else 'lost'}")
    # the other half of the gap: backtest picks the live desk never logged
    live_keys = {(x["date"], x["game"]) for rs in out.values() for x in rs}
    never, n_bt = [], 0
    for r in rows:
        ph = g._sig(g._logit(r["p_mkt"]) + w * (g._logit(r["p_elo"]) - g._logit(r["p_mkt"])))
        for sd, pp, px in (("home", ph, r["ml_home"]), ("away", 1 - ph, r["ml_away"])):
            dd = g._dec(px)
            if dd and pp * dd - 1 >= g.MIN_EDGE:
                n_bt += 1
                won = (r["y"] == 1.0) == (sd == "home")
                if (r["date"], r["matchup"]) not in live_keys:
                    never.append({"date": r["date"], "won": won, "u": (dd - 1) if won else -1.0})
    first_live = min((x["date"] for rs in out.values() for x in rs), default=None)
    before = [x for x in never if first_live and x["date"] < first_live]
    after = [x for x in never if first_live and x["date"] >= first_live]
    f = lambda rs: f"{len(rs)} bets, {sum(x['won'] for x in rs)}-{len(rs) - sum(x['won'] for x in rs)}, {sum(x['u'] for x in rs):+.2f}u"
    print(f"Backtest picks all season: {n_bt}. Never logged live: before the first live pick ({first_live}): {f(before)}; since then: {f(after)}")


if __name__ == "__main__":
    main()
