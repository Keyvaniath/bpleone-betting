# NBA lineup-strength study (pre-registered 2026-12-15, before any result)

## Why
NBA desk v2 (Elo + abnormal value missing + back-to-back) is NO EDGE. On this
season's 378 DraftKings-priced games through 2026-12-14 its Elo log loss is
0.6406 against the market's 0.6029: Elo is far from the price. Team Elo cannot
see roster changes (trades, signings, a star returning or leaving), and the v2
availability term only counts players who have already appeared for the team
THIS season, relative to the team's own running average. NBA prices move on who
plays. A team rating built from the players who actually take the floor carries
a traded player's value to his new team on day one.

## The new feature
Lineup value of a team in a game = sum over its players who play of
expected minutes x (Game Score per minute - replacement rate), scaled down to
240 minutes when the expected minutes add up to more (the extra minutes would
not be played). Player rates and expected minutes are the existing
`nba_avail` walk-forward state (no new constants; 240 = 5 x 48 is fixed by the
game). Backtest: players who appeared (same ceiling caveat as v2). Live: the
team's roster minus ESPN Out, Day-To-Day at half weight.

Feature: lineup = lineup value(home) - lineup value(away).

## Variants (each fitted on 2025-26 from Nov 15 to season start, as v2 is)
- V0 current: [logit(Elo), abnormal missing (away - home), b2b, 1]
- **V1 PRIMARY: [logit(Elo), lineup, b2b, 1]**
- V2 both: [logit(Elo), lineup, abnormal missing, b2b, 1]

## Rule (fixed now)
V1 replaces V0 on the live desk only if its blend log loss on this season's
DraftKings-priced games (game_lines_desk.backtest) is lower than V0's. The
verdict gate is unchanged (NO EDGE / UNPROVEN / PROMISING). V2 is reported but
not chosen on its result. One run; no second round on this season.

## Result
Run once on 2026-12-15 (`tools/nba_lineup_study.py`, output `data/nba_lineup_study.json`).
378 DraftKings-priced games this season (2026-10-20 to 2026-12-14). Market log loss 0.6029.
V0 reproduces the live desk exactly.

| Variant | Fit LL (2025-26) | Elo+model LL | Blend LL | w | Gain CI90 | OOS bets |
|---|---|---|---|---|---|---|
| V0 current | 0.5848 | 0.6406 | 0.6029 | 0.00 | (0, 0) | 0 |
| **V1 lineup (primary)** | **0.5854** | **0.6137** | **0.6028** | **0.10** | **(-0.0013, 0.0013)** | **0** |
| V2 both | 0.5835 | 0.6234 | 0.6029 | 0.00 | (0, 0) | 0 |

Decision, per the rule above: V1's blend log loss (0.6028) is lower than V0's
(0.6029), so V1 replaces V0 as the live NBA model (`v3-lineup-rest`).

The model itself got much closer to the price (0.6406 -> 0.6137), which is the
real finding: who takes the floor matters more than how a team's absences
compare with its usual. It still does not beat DraftKings by a margin that
counts. The verdict moves from NO EDGE to **UNPROVEN** (a forward test, never
curated), and with w = 0.1 the desk will very rarely pick.

V2 fitted last season best but did worse this season; it is not chosen on
this result. No second round on this season.

Known asymmetry: live, a player traded in counts for his new team only after
his first appearance there (the roster is built from appearances); the backtest
sees him from that first game too, so the two agree except on his debut.
