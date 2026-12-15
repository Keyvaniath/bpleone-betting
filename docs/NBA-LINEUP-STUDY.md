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
(filled in after the single run)
