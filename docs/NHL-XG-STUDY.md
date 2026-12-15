# NHL xG study -- pre-registration (written 2026-12-15 ~04:05Z, before any result)

Brandon (12/15): keep the NFL desk running; build the NHL desk out, then NBA.

## Where the NHL desk stands (data/game_lines_desk.json, 12/14)
531 DraftKings-priced games this season. Known-starter model log loss vs the DK close:
blend 0.6510 vs DK 0.6511 at w 0.15, gain CI90 [-0.0010, +0.0012], 0 out-of-sample bets.
Verdict UNPROVEN, and at w 0.15 a 4% EV pick is close to impossible. The 10/28 entry in
CLAUDE.md says not to rerun the same test on the same box-score inputs; the next lever is
shot quality (xG). This study is that lever, tested once.

## New inputs (python/nhl_xg.py)
- Shot-level xG fitted on 2024-25 only (distance, angle, type, rebound, rush, manpower).
- Team xG form: EWMA (alpha 0.08, the shots feature's memory) of xGF - xGA per game.
- Goalie GSAx: (xG faced - goals allowed) / (xG faced + 60), starter minus the team's
  last-20-starts average, times league xG faced per team-game. Projected and known starter.

## Variants (all fitted on 2025-26 from Nov 1 only, the desk's existing fit window)
- V0 current: [logit Elo, shots, goalie GSAA, rest, 1]
- V1 xG replaces shots: [logit Elo, xG, goalie GSAA, rest, 1]
- **V2 PRIMARY, xG-native: [logit Elo, xG, goalie GSAx, rest, 1]**
- V3 everything: [logit Elo, shots, xG, goalie GSAA, goalie GSAx, rest, 1]

Each is judged with `game_lines_desk.backtest` unchanged, known-starter variant as the
headline (that is what the desk bets); projected variant reported alongside.

## Decision rule (fixed now)
- V2 replaces V0 in the desk only if its known-starter backtest log loss is lower than
  V0's on the same games. The desk's verdict gate (CI > 0, >= 50 OOS bets, OOS ROI > 0)
  is NOT changed and decides picks as it always has.
- V1 / V3 are reported, not chosen on their result.
- If V2 is not better than V0, the desk stays as it is, the xG data stays as context on
  nhl.html, and that result is written here. No second round of feature hunting on the
  same season.

## Result
Run once on 2026-12-15 (`tools/nhl_xg_study.py`, output `data/nhl_xg_study.json`).
xG coverage: 1,214 of 1,214 last-season games and 532 of 532 this-season games.
Scored on the 531 games with a DraftKings close. Market log loss 0.6511.

| Variant | Elo+model LL (known starter) | Blend LL | w | Gain CI90 | In-sample bets | OOS bets |
|---|---|---|---|---|---|---|
| V0 current | 0.6549 | 0.6510 | 0.15 | (-0.0010, 0.0012) | 1 | 0 |
| V1 xG for shots | 0.6526 | 0.6504 | 0.35 | (-0.0020, 0.0033) | 19 (+20%) | 0 |
| **V2 xG + GSAx (primary)** | **0.6539** | **0.6509** | **0.20** | **(-0.0012, 0.0016)** | **1** | **0** |
| V3 all | 0.6525 | 0.6503 | 0.40 | (-0.0023, 0.0037) | 33 (+25%) | 0 |

Decision, per the rule above: V2's known-starter log loss (0.6509) is lower than
V0's (0.6510), so V2 replaces V0 as the live NHL model (`v3-xg-gsax-rest`).
The gain is tiny and its interval straddles zero, so the verdict stays
**UNPROVEN** and the desk still rarely makes a pick.

V1 and V3 scored better than V2 on this season, but they were not the
pre-registered primary, so they are not chosen on this result. Neither has a
single out-of-sample bet, and their in-sample ROI comes from 19-33 bets, which
is noise at this size. They are candidates for a forward test next season, not
a switch now. No second round on this season.
