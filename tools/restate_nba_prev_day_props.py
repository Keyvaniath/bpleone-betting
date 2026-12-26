"""
One-time restatement (2026-12-26 audit): 80 NBA player props graded off the player's box score from the night
BEFORE the pick's own game.

How it happened: a pick is first tried 12 hours after it is written, which is the evening of its game, before that
game has a box row. The basketball grader then fell back to the day before (a rule meant for picks dated by UTC
tip-off before 2026-11-04) whenever the player had played the night before. all_picks_tracker._bball_game_day no
longer does that for NBA picks dated from 2026-11-04 (_NBA_ET_DATED_FROM); this script corrects the 80 already graded.

  void_dnp (54): the pick's own game was played on the pick date (final below) and the player has no box row for
                 it: the player did not play. Sportsbook rule: no action. The pick is voided (not settled), so it leaves
                 W-L and units; the wrong grade is kept under outcome.graded_off_wrong_game.
  regrade  (26): the player did play that game: the grade is re-read from that game's row. All 26 results stay
                 the same (the existing wrong-game pass had already checked them); only outcome is corrected.

The box logs keep about a week, so the evidence (each game's ESPN final, and the stat from the pick-date row) was
read from the git history of data/nba_player_gamelogs.json / nba_historical.json and is listed below.

    python tools/restate_nba_prev_day_props.py           # dry run: prints every change, writes nothing
    python tools/restate_nba_prev_day_props.py --apply   # writes data/all_picks_ledger.json

Run it after the PR that adds _NBA_ET_DATED_FROM is merged (--apply refuses otherwise: the old grader would
re-settle a voided pick off the previous night). Idempotent: a pick already restated, or one that changed since the
audit (result or graded day differ), is skipped and reported. Headline totals refresh on the next tracker run.
"""
from __future__ import annotations

import os
import sys
import json
import argparse
import datetime as dt

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "python"))
import all_picks_tracker as T  # noqa: E402

TAG = "restate 2026-12-26: NBA prop graded off the night before its game"

# pick_id, its recorded result, the day it was wrongly graded off, the pick-date game's final (ESPN event id), and
# for "regrade" the pick-date row's stat value.
MANIFEST = [
    {"pick_id": "nba_pra_pra_under_33_5|NBA|zion_williamson|PRA_UNDER_33_5|2026-11-09", "was": "won", "wrong_day": "2026-11-08", "final": "NO 87 @ GS 138", "espn_id": "401909959", "action": "void_dnp"},
    {"pick_id": "nba_tov_tov_under_2_5|NBA|zion_williamson|TOV_UNDER_2_5|2026-11-09", "was": "won", "wrong_day": "2026-11-08", "final": "NO 87 @ GS 138", "espn_id": "401909959", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_3_0|NBA|jalen_green|FTA_UNDER_3_0|2026-11-10", "was": "won", "wrong_day": "2026-11-09", "final": "LAC 110 @ PHX 133", "espn_id": "401909962", "action": "regrade", "stat": "fta", "actual": 2, "line": 3.0, "side": "under"},
    {"pick_id": "nba_pra_pra_under_33_5|NBA|paul_george|PRA_UNDER_33_5|2026-11-11", "was": "lost", "wrong_day": "2026-11-10", "final": "BOS 98 @ TOR 93", "espn_id": "401909968", "action": "void_dnp"},
    {"pick_id": "nba_3pm_3pm_over_1_5|NBA|norman_powell|3PM_OVER_1_5|2026-11-14", "was": "won", "wrong_day": "2026-11-13", "final": "CHI 117 @ MIN 106", "espn_id": "401909984", "action": "regrade", "stat": "fg3m", "actual": 3, "line": 1.5, "side": "over"},
    {"pick_id": "nba_3pm_3pm_under_1_5|NBA|buddy_hield|3PM_UNDER_1_5|2026-11-14", "was": "lost", "wrong_day": "2026-11-13", "final": "CHI 117 @ MIN 106", "espn_id": "401909984", "action": "regrade", "stat": "fg3m", "actual": 4, "line": 1.5, "side": "under"},
    {"pick_id": "nba_3pm_3pm_under_3_5|NBA|donovan_mitchell|3PM_UNDER_3_5|2026-11-14", "was": "lost", "wrong_day": "2026-11-13", "final": "DAL 117 @ CLE 127", "espn_id": "401909981", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_11_0|NBA|giannis_antetokounmpo|FTA_UNDER_11_0|2026-11-14", "was": "won", "wrong_day": "2026-11-13", "final": "DET 117 @ MIA 137", "espn_id": "401909982", "action": "regrade", "stat": "fta", "actual": 9, "line": 11.0, "side": "under"},
    {"pick_id": "nba_fta_fta_under_6_0|NBA|donovan_mitchell|FTA_UNDER_6_0|2026-11-14", "was": "won", "wrong_day": "2026-11-13", "final": "DAL 117 @ CLE 127", "espn_id": "401909981", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_7_0|NBA|norman_powell|FTA_UNDER_7_0|2026-11-14", "was": "won", "wrong_day": "2026-11-13", "final": "CHI 117 @ MIN 106", "espn_id": "401909984", "action": "regrade", "stat": "fta", "actual": 2, "line": 7.0, "side": "under"},
    {"pick_id": "nba_pa_pa_under_27_0|NBA|james_harden|PA_UNDER_27_0|2026-11-14", "was": "lost", "wrong_day": "2026-11-13", "final": "DAL 117 @ CLE 127", "espn_id": "401909981", "action": "void_dnp"},
    {"pick_id": "nba_tov_tov_over_2_5|NBA|giannis_antetokounmpo|TOV_OVER_2_5|2026-11-14", "was": "won", "wrong_day": "2026-11-13", "final": "DET 117 @ MIA 137", "espn_id": "401909982", "action": "regrade", "stat": "to", "actual": 3, "line": 2.5, "side": "over"},
    {"pick_id": "nba_fta_fta_under_3_5|NBA|kyrie_irving|FTA_UNDER_3_5|2026-11-15", "was": "lost", "wrong_day": "2026-11-14", "final": "DAL 94 @ BOS 131", "espn_id": "401909989", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_32_5|NBA|kyrie_irving|PRA_UNDER_32_5|2026-11-15", "was": "lost", "wrong_day": "2026-11-14", "final": "DAL 94 @ BOS 131", "espn_id": "401909989", "action": "void_dnp"},
    {"pick_id": "nba_3pm_3pm_under_4_0|NBA|lamelo_ball|3PM_UNDER_4_0|2026-11-17", "was": "won", "wrong_day": "2026-11-16", "final": "POR 105 @ MIN 106", "espn_id": "401910003", "action": "regrade", "stat": "fg3m", "actual": 3, "line": 4.0, "side": "under"},
    {"pick_id": "nba_fta_fta_under_6_0|NBA|damian_lillard|FTA_UNDER_6_0|2026-11-17", "was": "won", "wrong_day": "2026-11-16", "final": "POR 105 @ MIN 106", "espn_id": "401910003", "action": "regrade", "stat": "fta", "actual": 5, "line": 6.0, "side": "under"},
    {"pick_id": "nba_pa_pa_under_26_5|NBA|lamelo_ball|PA_UNDER_26_5|2026-11-17", "was": "won", "wrong_day": "2026-11-16", "final": "POR 105 @ MIN 106", "espn_id": "401910003", "action": "regrade", "stat": "pts_ast", "actual": 20, "line": 26.5, "side": "under"},
    {"pick_id": "nba_pra_pra_under_32_5|NBA|lamelo_ball|PRA_UNDER_32_5|2026-11-17", "was": "won", "wrong_day": "2026-11-16", "final": "POR 105 @ MIN 106", "espn_id": "401910003", "action": "regrade", "stat": "pra", "actual": 29, "line": 32.5, "side": "under"},
    {"pick_id": "nba_3pm_3pm_over_0_5|NBA|scottie_barnes|3PM_OVER_0_5|2026-11-18", "was": "won", "wrong_day": "2026-11-17", "final": "WSH 103 @ TOR 99", "espn_id": "401910012", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_6_0|NBA|rj_barrett|FTA_UNDER_6_0|2026-11-18", "was": "won", "wrong_day": "2026-11-17", "final": "WSH 103 @ TOR 99", "espn_id": "401910012", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_6_0|NBA|scottie_barnes|FTA_UNDER_6_0|2026-11-18", "was": "won", "wrong_day": "2026-11-17", "final": "WSH 103 @ TOR 99", "espn_id": "401910012", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_7_5|NBA|cade_cunningham|FTA_UNDER_7_5|2026-11-18", "was": "won", "wrong_day": "2026-11-17", "final": "DET 122 @ NO 109", "espn_id": "401910013", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_36_5|NBA|rj_barrett|PRA_UNDER_36_5|2026-11-18", "was": "won", "wrong_day": "2026-11-17", "final": "WSH 103 @ TOR 99", "espn_id": "401910012", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_40_5|NBA|scottie_barnes|PRA_UNDER_40_5|2026-11-18", "was": "won", "wrong_day": "2026-11-17", "final": "WSH 103 @ TOR 99", "espn_id": "401910012", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_42_5|NBA|cade_cunningham|PRA_UNDER_42_5|2026-11-18", "was": "won", "wrong_day": "2026-11-17", "final": "DET 122 @ NO 109", "espn_id": "401910013", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_8_0|NBA|zion_williamson|FTA_UNDER_8_0|2026-11-21", "was": "won", "wrong_day": "2026-11-20", "final": "NO 91 @ SA 114", "espn_id": "401910027", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_33_5|NBA|zion_williamson|PRA_UNDER_33_5|2026-11-21", "was": "lost", "wrong_day": "2026-11-20", "final": "NO 91 @ SA 114", "espn_id": "401910027", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_34_5|NBA|domantas_sabonis|PRA_UNDER_34_5|2026-11-21", "was": "lost", "wrong_day": "2026-11-20", "final": "BOS 96 @ SAC 97", "espn_id": "401910028", "action": "regrade", "stat": "pra", "actual": 36, "line": 34.5, "side": "under"},
    {"pick_id": "nba_pra_pra_under_34_5|NBA|pascal_siakam|PRA_UNDER_34_5|2026-11-23", "was": "won", "wrong_day": "2026-11-22", "final": "OKC 120 @ IND 125", "espn_id": "401910038", "action": "regrade", "stat": "pra", "actual": 33, "line": 34.5, "side": "under"},
    {"pick_id": "nba_pa_pa_under_26_0|NBA|lebron_james|PA_UNDER_26_0|2026-11-28", "was": "lost", "wrong_day": "2026-11-27", "final": "PHI 93 @ HOU 131", "espn_id": "401910050", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_34_5|NBA|lebron_james|PRA_UNDER_34_5|2026-11-28", "was": "won", "wrong_day": "2026-11-27", "final": "PHI 93 @ HOU 131", "espn_id": "401910050", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_36_5|NBA|joel_embiid|PRA_UNDER_36_5|2026-11-28", "was": "won", "wrong_day": "2026-11-27", "final": "PHI 93 @ HOU 131", "espn_id": "401910050", "action": "void_dnp"},
    {"pick_id": "nba_ra_ra_under_15_5|NBA|lebron_james|RA_UNDER_15_5|2026-11-28", "was": "won", "wrong_day": "2026-11-27", "final": "PHI 93 @ HOU 131", "espn_id": "401910050", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_41_5|NBA|alperen_sengun|PRA_UNDER_41_5|2026-12-01", "was": "won", "wrong_day": "2026-11-30", "final": "TOR 114 @ HOU 119", "espn_id": "401910072", "action": "regrade", "stat": "pra", "actual": 37, "line": 41.5, "side": "under"},
    {"pick_id": "nba_ra_ra_under_18_0|NBA|alperen_sengun|RA_UNDER_18_0|2026-12-01", "was": "won", "wrong_day": "2026-11-30", "final": "TOR 114 @ HOU 119", "espn_id": "401910072", "action": "regrade", "stat": "reb_ast", "actual": 18, "line": 18.0, "side": "under"},
    {"pick_id": "nba_tov_tov_under_3_5|NBA|alperen_sengun|TOV_UNDER_3_5|2026-12-01", "was": "won", "wrong_day": "2026-11-30", "final": "TOR 114 @ HOU 119", "espn_id": "401910072", "action": "regrade", "stat": "to", "actual": 2, "line": 3.5, "side": "under"},
    {"pick_id": "nba_3pm_3pm_over_0_5|NBA|scottie_barnes|3PM_OVER_0_5|2026-12-02", "was": "won", "wrong_day": "2026-12-01", "final": "TOR 109 @ SA 120", "espn_id": "401910088", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_4_5|NBA|lebron_james|FTA_UNDER_4_5|2026-12-02", "was": "won", "wrong_day": "2026-12-01", "final": "DEN 103 @ PHI 119", "espn_id": "401910077", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_5_5|NBA|karl_anthony_towns|FTA_UNDER_5_5|2026-12-02", "was": "won", "wrong_day": "2026-12-01", "final": "NY 103 @ MIL 114", "espn_id": "401910080", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_8_0|NBA|joel_embiid|FTA_UNDER_8_0|2026-12-02", "was": "won", "wrong_day": "2026-12-01", "final": "DEN 103 @ PHI 119", "espn_id": "401910077", "action": "void_dnp"},
    {"pick_id": "nba_pa_pa_under_27_0|NBA|lebron_james|PA_UNDER_27_0|2026-12-02", "was": "won", "wrong_day": "2026-12-01", "final": "DEN 103 @ PHI 119", "espn_id": "401910077", "action": "void_dnp"},
    {"pick_id": "nba_pr_pr_under_21_0|NBA|rudy_gobert|PR_UNDER_21_0|2026-12-02", "was": "lost", "wrong_day": "2026-12-01", "final": "MIN 124 @ LAC 122", "espn_id": "401910084", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_24_5|NBA|rudy_gobert|PRA_UNDER_24_5|2026-12-02", "was": "lost", "wrong_day": "2026-12-01", "final": "MIN 124 @ LAC 122", "espn_id": "401910084", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_34_5|NBA|lebron_james|PRA_UNDER_34_5|2026-12-02", "was": "won", "wrong_day": "2026-12-01", "final": "DEN 103 @ PHI 119", "espn_id": "401910077", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_36_5|NBA|joel_embiid|PRA_UNDER_36_5|2026-12-02", "was": "won", "wrong_day": "2026-12-01", "final": "DEN 103 @ PHI 119", "espn_id": "401910077", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_41_5|NBA|scottie_barnes|PRA_UNDER_41_5|2026-12-02", "was": "lost", "wrong_day": "2026-12-01", "final": "TOR 109 @ SA 120", "espn_id": "401910088", "action": "void_dnp"},
    {"pick_id": "nba_ra_ra_under_15_5|NBA|lebron_james|RA_UNDER_15_5|2026-12-02", "was": "won", "wrong_day": "2026-12-01", "final": "DEN 103 @ PHI 119", "espn_id": "401910077", "action": "void_dnp"},
    {"pick_id": "nba_tov_tov_under_3_0|NBA|karl_anthony_towns|TOV_UNDER_3_0|2026-12-02", "was": "lost", "wrong_day": "2026-12-01", "final": "NY 103 @ MIL 114", "espn_id": "401910080", "action": "void_dnp"},
    {"pick_id": "nba_3pm_3pm_over_1_5|NBA|derrick_white|3PM_OVER_1_5|2026-12-14", "was": "won", "wrong_day": "2026-12-13", "final": "WSH 103 @ BOS 134", "espn_id": "401910107", "action": "regrade", "stat": "fg3m", "actual": 3, "line": 1.5, "side": "over"},
    {"pick_id": "nba_fta_fta_under_6_0|NBA|alperen_sengun|FTA_UNDER_6_0|2026-12-14", "was": "won", "wrong_day": "2026-12-13", "final": "NY 113 @ HOU 107", "espn_id": "401910111", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_6_0|NBA|kevin_durant|FTA_UNDER_6_0|2026-12-14", "was": "lost", "wrong_day": "2026-12-13", "final": "NY 113 @ HOU 107", "espn_id": "401910111", "action": "regrade", "stat": "fta", "actual": 7, "line": 6.0, "side": "under"},
    {"pick_id": "nba_fta_fta_under_6_0|NBA|rj_barrett|FTA_UNDER_6_0|2026-12-14", "was": "won", "wrong_day": "2026-12-13", "final": "TOR 99 @ CHA 110", "espn_id": "401910104", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_33_5|NBA|kevin_durant|PRA_UNDER_33_5|2026-12-14", "was": "lost", "wrong_day": "2026-12-13", "final": "NY 113 @ HOU 107", "espn_id": "401910111", "action": "regrade", "stat": "pra", "actual": 39, "line": 33.5, "side": "under"},
    {"pick_id": "nba_pra_pra_under_34_5|NBA|rj_barrett|PRA_UNDER_34_5|2026-12-14", "was": "won", "wrong_day": "2026-12-13", "final": "TOR 99 @ CHA 110", "espn_id": "401910104", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_34_5|NBA|zion_williamson|PRA_UNDER_34_5|2026-12-14", "was": "won", "wrong_day": "2026-12-13", "final": "NO 103 @ LAL 111", "espn_id": "401910114", "action": "regrade", "stat": "pra", "actual": 32, "line": 34.5, "side": "under"},
    {"pick_id": "nba_pra_pra_under_40_5|NBA|alperen_sengun|PRA_UNDER_40_5|2026-12-14", "was": "won", "wrong_day": "2026-12-13", "final": "NY 113 @ HOU 107", "espn_id": "401910111", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_46_5|NBA|jayson_tatum|PRA_UNDER_46_5|2026-12-14", "was": "lost", "wrong_day": "2026-12-13", "final": "WSH 103 @ BOS 134", "espn_id": "401910107", "action": "void_dnp"},
    {"pick_id": "nba_ra_ra_under_15_5|NBA|jayson_tatum|RA_UNDER_15_5|2026-12-14", "was": "lost", "wrong_day": "2026-12-13", "final": "WSH 103 @ BOS 134", "espn_id": "401910107", "action": "void_dnp"},
    {"pick_id": "nba_tov_tov_under_3_0|NBA|alperen_sengun|TOV_UNDER_3_0|2026-12-14", "was": "lost", "wrong_day": "2026-12-13", "final": "NY 113 @ HOU 107", "espn_id": "401910111", "action": "void_dnp"},
    {"pick_id": "nba_3pm_3pm_under_2_5|NBA|devin_vassell|3PM_UNDER_2_5|2026-12-16", "was": "won", "wrong_day": "2026-12-15", "final": "SA 106 @ TOR 93", "espn_id": "401910123", "action": "regrade", "stat": "fg3m", "actual": 2, "line": 2.5, "side": "under"},
    {"pick_id": "nba_pra_pra_under_37_5|NBA|donovan_mitchell|PRA_UNDER_37_5|2026-12-16", "was": "won", "wrong_day": "2026-12-15", "final": "CLE 130 @ ORL 112", "espn_id": "401910121", "action": "regrade", "stat": "pra", "actual": 28, "line": 37.5, "side": "under"},
    {"pick_id": "nba_fta_fta_under_4_5|NBA|tyrese_haliburton|FTA_UNDER_4_5|2026-12-17", "was": "won", "wrong_day": "2026-12-16", "final": "POR 108 @ IND 100", "espn_id": "401910130", "action": "void_dnp"},
    {"pick_id": "nba_pa_pa_under_26_0|NBA|kyrie_irving|PA_UNDER_26_0|2026-12-17", "was": "won", "wrong_day": "2026-12-16", "final": "DAL 108 @ PHI 111", "espn_id": "401910131", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_31_5|NBA|kyrie_irving|PRA_UNDER_31_5|2026-12-17", "was": "won", "wrong_day": "2026-12-16", "final": "DAL 108 @ PHI 111", "espn_id": "401910131", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_36_5|NBA|tyrese_haliburton|PRA_UNDER_36_5|2026-12-17", "was": "won", "wrong_day": "2026-12-16", "final": "POR 108 @ IND 100", "espn_id": "401910130", "action": "void_dnp"},
    {"pick_id": "nba_3pm_3pm_under_5_0|NBA|luka_doncic|3PM_UNDER_5_0|2026-12-19", "was": "lost", "wrong_day": "2026-12-18", "final": "LAL 114 @ DEN 106", "espn_id": "401910148", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_52_5|NBA|luka_doncic|PRA_UNDER_52_5|2026-12-19", "was": "lost", "wrong_day": "2026-12-18", "final": "LAL 114 @ DEN 106", "espn_id": "401910148", "action": "void_dnp"},
    {"pick_id": "nba_ra_ra_under_16_5|NBA|luka_doncic|RA_UNDER_16_5|2026-12-19", "was": "lost", "wrong_day": "2026-12-18", "final": "LAL 114 @ DEN 106", "espn_id": "401910148", "action": "void_dnp"},
    {"pick_id": "nba_tov_tov_under_5_0|NBA|luka_doncic|TOV_UNDER_5_0|2026-12-19", "was": "lost", "wrong_day": "2026-12-18", "final": "LAL 114 @ DEN 106", "espn_id": "401910148", "action": "void_dnp"},
    {"pick_id": "nba_fta_fta_under_3_5|NBA|darius_garland|FTA_UNDER_3_5|2026-12-21", "was": "won", "wrong_day": "2026-12-20", "final": "DEN 126 @ LAC 88", "espn_id": "401910168", "action": "void_dnp"},
    {"pick_id": "nba_pa_pa_under_28_0|NBA|darius_garland|PA_UNDER_28_0|2026-12-21", "was": "lost", "wrong_day": "2026-12-20", "final": "DEN 126 @ LAC 88", "espn_id": "401910168", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_30_5|NBA|darius_garland|PRA_UNDER_30_5|2026-12-21", "was": "lost", "wrong_day": "2026-12-20", "final": "DEN 126 @ LAC 88", "espn_id": "401910168", "action": "void_dnp"},
    {"pick_id": "nba_ra_ra_under_10_0|NBA|darius_garland|RA_UNDER_10_0|2026-12-21", "was": "lost", "wrong_day": "2026-12-20", "final": "DEN 126 @ LAC 88", "espn_id": "401910168", "action": "void_dnp"},
    {"pick_id": "nba_3pm_3pm_under_2_5|NBA|trae_young|3PM_UNDER_2_5|2026-12-23", "was": "won", "wrong_day": "2026-12-22", "final": "CLE 125 @ WSH 112", "espn_id": "401910174", "action": "regrade", "stat": "fg3m", "actual": 2, "line": 2.5, "side": "under"},
    {"pick_id": "nba_fta_fta_under_6_0|NBA|anthony_davis|FTA_UNDER_6_0|2026-12-23", "was": "won", "wrong_day": "2026-12-22", "final": "CLE 125 @ WSH 112", "espn_id": "401910174", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_32_5|NBA|rj_barrett|PRA_UNDER_32_5|2026-12-23", "was": "won", "wrong_day": "2026-12-22", "final": "TOR 104 @ MEM 141", "espn_id": "401910180", "action": "regrade", "stat": "pra", "actual": 25, "line": 32.5, "side": "under"},
    {"pick_id": "nba_pra_pra_under_32_5|NBA|trae_young|PRA_UNDER_32_5|2026-12-23", "was": "won", "wrong_day": "2026-12-22", "final": "CLE 125 @ WSH 112", "espn_id": "401910174", "action": "regrade", "stat": "pra", "actual": 28, "line": 32.5, "side": "under"},
    {"pick_id": "nba_pra_pra_under_40_5|NBA|anthony_davis|PRA_UNDER_40_5|2026-12-23", "was": "won", "wrong_day": "2026-12-22", "final": "CLE 125 @ WSH 112", "espn_id": "401910174", "action": "void_dnp"},
    {"pick_id": "nba_pra_pra_under_44_5|NBA|shai_gilgeous_alexander|PRA_UNDER_44_5|2026-12-23", "was": "won", "wrong_day": "2026-12-22", "final": "OKC 108 @ NO 98", "espn_id": "401910182", "action": "regrade", "stat": "pra", "actual": 28, "line": 44.5, "side": "under"},
    {"pick_id": "nba_ra_ra_under_10_5|NBA|shai_gilgeous_alexander|RA_UNDER_10_5|2026-12-23", "was": "won", "wrong_day": "2026-12-22", "final": "OKC 108 @ NO 98", "espn_id": "401910182", "action": "regrade", "stat": "reb_ast", "actual": 8, "line": 10.5, "side": "under"}
]


def _restate(p, e, now):
    pd = str(p.get("date") or "")[:10]
    old_out = p.get("outcome") or {}
    if e["action"] == "void_dnp":
        note = (f"no action: {p.get('player_or_matchup')} did not play in {e['final']} on {pd} "
                f"(ESPN {e['espn_id']}); was graded off the player's {e['wrong_day']} box score")
        p["settled"] = False
        p["result"] = "pending"
        p["payout_units"] = None
        p.pop("settled_at", None)
        p["voided"] = True
        p["voided_at"] = now
        p["voided_reason"] = note
        p["outcome"] = {"no_action": note, "graded_off_wrong_game": old_out}
        new = "void"
    else:
        val, line, side = e["actual"], float(e["line"]), e["side"]
        won = (val > line) if side == "over" else not (val > line)
        new = "won" if won else "lost"
        p["outcome"] = {"stat": e["stat"], "actual": val, "line": line, "side": side.upper(),
                        "verify": f"{p.get('player_or_matchup')} \u2014 {e['stat']} = {val} (line {line}, bet {side}) on {pd}",
                        "check": f"re-read from the {pd} game ({e['final']}); was graded off {e['wrong_day']}"}
        if new != p.get("result"):
            dec = T._american_to_decimal(T._price_american(p))
            if dec is None:
                return None
            p["result"] = new
            p["payout_units"] = round(dec - 1, 4) if new == "won" else -1.0
    p.setdefault("resettle_log", []).append({"at": now, "from": e["was"], "to": new, "reason": TAG})
    return new


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--apply", action="store_true", help="write data/all_picks_ledger.json (default: dry run)")
    args = ap.parse_args(argv)
    if args.apply and not hasattr(T, "_NBA_ET_DATED_FROM"):
        sys.exit("refusing --apply: all_picks_tracker has no _NBA_ET_DATED_FROM yet (merge the grader fix first)")
    doc = T._load(T.OUT)
    picks = doc.get("picks") or []
    by_id = {p.get("pick_id"): p for p in picks}
    now = dt.datetime.now().isoformat(timespec="seconds")
    before = {"won": 0, "lost": 0, "units": 0.0}
    after = {"won": 0, "lost": 0, "void": 0, "units": 0.0}
    n_done, skipped = 0, []
    for e in MANIFEST:
        p = by_id.get(e["pick_id"])
        if p is None:
            skipped.append((e["pick_id"], "not in the working ledger"))
            continue
        if any(r.get("reason") == TAG for r in (p.get("resettle_log") or [])):
            skipped.append((e["pick_id"], "already restated"))
            continue
        verify = str((p.get("outcome") or {}).get("verify") or "")
        if (not p.get("settled") or p.get("voided") or p.get("result") != e["was"]
                or not verify.endswith(" on " + e["wrong_day"])):
            skipped.append((e["pick_id"], f"changed since the audit (result {p.get('result')}, verify ...{verify[-14:]})"))
            continue
        before[e["was"]] += 1
        before["units"] += float(p.get("payout_units") or 0)
        new = _restate(p, e, now)
        if new is None:
            skipped.append((e["pick_id"], "no price on record"))
            continue
        after[new] += 1
        after["units"] += float(p.get("payout_units") or 0) if new != "void" else 0.0
        n_done += 1
        print(f"  {e['action']:8s} {e['pick_id']}: {e['was']} -> {new}  ({e['final']})")
    print(f"\n{n_done} restated, {len(skipped)} skipped")
    for pid, why in skipped:
        print(f"  skipped {pid}: {why}")
    print(f"these picks before: {before['won']}-{before['lost']}, {before['units']:+.3f}u")
    print(f"these picks after:  {after['won']}-{after['lost']}, {after['void']} void, {after['units']:+.3f}u")
    if not args.apply:
        print("dry run: nothing written (add --apply to write the ledger)")
        return 0
    if n_done:
        tmp = T.OUT + ".tmp"
        with open(tmp, "w") as f:
            json.dump(doc, f, indent=2)
        os.replace(tmp, T.OUT)
        print(f"wrote {T.OUT}; headline totals refresh on the next all_picks_tracker run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
