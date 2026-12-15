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
(filled in after the single run)
