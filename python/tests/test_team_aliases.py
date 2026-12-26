"""2026-12-26 audit: the game matcher names teams through an explicit alias table, never by part of a name."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import all_picks_tracker as T  # noqa: E402
import team_aliases as TA  # noqa: E402


def test_league_sizes():
    assert len(TA.NHL_TEAMS) == 32 and len(TA.NBA_TEAMS) == 30 and len(TA.WNBA_TEAMS) == 15


@pytest.mark.parametrize("league", ["NHL", "NBA", "WNBA"])
def test_every_alias_names_its_team_and_no_other(league):
    teams = TA.LEAGUES[league]
    full = {code: aliases[1] if len(aliases) > 1 else code for code, aliases in teams.items()}
    for code, aliases in teams.items():
        for a in aliases + (code,):
            for spelled in (a, a.upper(), a.lower(), f" {a} "):
                assert TA.team_key(league, spelled) == code, (league, spelled)
            for other in teams:
                # vs the feed's code alone, its full name alone, and both
                for ab, nm in ((other, None), ("", full[other]), (other, full[other])):
                    assert TA.same_team(league, a, ab, nm) == (other == code), (league, a, other, ab, nm)


def test_known_code_variants():
    pairs = {"NHL": [("LAK", "LA"), ("NJD", "NJ"), ("SJS", "SJ"), ("TBL", "TB"), ("VEG", "VGK"), ("UTAH", "UTA"),
                     ("WAS", "WSH"), ("Montréal Canadiens", "MTL"), ("St. Louis Blues", "STL")],
             "NBA": [("NYK", "NY"), ("GSW", "GS"), ("SAS", "SA"), ("NOP", "NO"), ("UTA", "UTAH"), ("WAS", "WSH"),
                     ("PHO", "PHX"), ("LA", "LAC"), ("LA CLIPPERS", "LAC"), ("BRK", "BKN")],
             "WNBA": [("CONN", "CON"), ("GOL", "GS"), ("GSV", "GS"), ("LAS", "LA"), ("LVA", "LV"), ("NYL", "NY")]}
    for league, rows in pairs.items():
        for spelled, code in rows:
            assert TA.team_key(league, spelled) == code, (league, spelled)


def test_no_partial_matches():
    # the substrings the old matcher accepted
    assert not TA.same_team("NHL", "New York Islanders", "LA", "Los Angeles Kings")
    assert not TA.same_team("NHL", "Philadelphia Flyers", "LA", "Los Angeles Kings")
    assert not TA.same_team("NHL", "Ottawa Senators", "TOR", "Toronto Maple Leafs")
    assert not TA.same_team("NHL", "Calgary Flames", "FLA", "Florida Panthers")
    assert not TA.same_team("NBA", "LA", "LAL", "Los Angeles Lakers")
    assert TA.team_key("NHL", "New York") is None and TA.team_key("NBA", "Los Angeles") is None
    # unknown teams (exhibitions) only match their whole name
    assert TA.same_team("NBA", "World", "WORLD", None) and not TA.same_team("NBA", "Wor", "WORLD", None)


def _g(date, away, home, a_s, h_s, a_nm="", h_nm=""):
    return {"date": date, "away_abbrev": away, "home_abbrev": home, "away_name": a_nm, "home_name": h_nm,
            "away_score": a_s, "home_score": h_s}


NHL_GAMES = [
    _g("2026-10-22", "LA", "NYI", 3, 2, "Los Angeles Kings", "New York Islanders"),
    _g("2026-10-22", "NYR", "TOR", 4, 5, "New York Rangers", "Toronto Maple Leafs"),
    _g("2026-11-19", "LA", "TOR", 4, 3, "Los Angeles Kings", "Toronto Maple Leafs"),
    _g("2026-11-19", "PHI", "OTT", 6, 5, "Philadelphia Flyers", "Ottawa Senators"),
    _g("2026-10-17", "VAN", "FLA", 2, 3, "Vancouver Canucks", "Florida Panthers"),
]


def test_nhl_matcher_no_such_game():
    # NYI @ NYR on 10/22 did not exist; the old matcher graded it off LA @ NYI ("LA" inside "Islanders")
    assert T._find_nhl_game("New York Islanders @ New York Rangers", "2026-10-22", NHL_GAMES) is None
    assert T._find_nhl_game("Vancouver Canucks @ Calgary Flames", "2026-10-17", NHL_GAMES) is None


def test_nhl_matcher_picks_the_right_game_on_a_busy_night():
    g = T._find_nhl_game("Philadelphia Flyers @ Ottawa Senators", "2026-11-19", NHL_GAMES)
    assert (g["away_abbrev"], g["home_abbrev"]) == ("PHI", "OTT")
    g = T._find_nhl_game("LAK @ TOR", "2026-11-19", NHL_GAMES)
    assert (g["away_abbrev"], g["home_abbrev"]) == ("LA", "TOR")
    pick = {"sport": "NHL", "player_or_matchup": "Philadelphia Flyers @ Ottawa Senators", "market": "AWAY_PLUS_1.5",
            "source": "nhl_pl_away_plus_1.5", "date": "2026-11-19"}
    assert T._grade_nhl_pick(pick, {}, NHL_GAMES) == "won"
    assert pick["outcome"]["final_score"] == "PHI 6 @ OTT 5"


NBA_GAMES = [
    _g("2026-11-02", "TOR", "LAC", 125, 118, "Toronto Raptors", "LA Clippers"),
    _g("2026-11-02", "MIA", "LAL", 117, 138, "Miami Heat", "Los Angeles Lakers"),
]


def test_nba_team_total_la_is_the_clippers():
    p = {"sport": "NBA", "player_or_matchup": "LA  (TOR @ LA )", "market": "TEAM_PTS_UNDER_119.5", "date": "2026-11-02"}
    assert T._grade_wnba_team_total(p, NBA_GAMES) == "won"          # LAC scored 118; was graded off TOR's 125
    assert p["outcome"]["team_total"] == 118


def test_nba_team_total_never_reads_another_game():
    p = {"sport": "NBA", "player_or_matchup": "MIA (MIA @ LA )", "market": "TEAM_PTS_UNDER_117.5", "date": "2026-11-03"}
    assert T._grade_wnba_team_total(p, NBA_GAMES) is None            # 'mia @ la' was inside 'mia @ lal'
    p = {"sport": "NBA", "player_or_matchup": "MIAMI HEAT @ LOS ANGELES LAKERS", "market": "HOME_TOTAL_OVER_109.7",
         "date": "2026-11-02"}
    assert T._grade_wnba_team_total(p, NBA_GAMES) == "won"


def test_nba_moneyline_uses_the_alias_table():
    p = {"sport": "NBA", "player_or_matchup": "LA @ LAL", "market": "ML_AWAY", "date": "2026-11-02"}
    assert T._grade_wnba_pick(p, {}, NBA_GAMES) is None
    p = {"sport": "NBA", "player_or_matchup": "TORONTO RAPTORS @ LA CLIPPERS", "market": "ML_AWAY", "date": "2026-11-02"}
    assert T._grade_wnba_pick(p, {}, NBA_GAMES) == "won"


# MLB keeps its prefix-tolerant side test (_mlb_same_game): model codes TBR/KCR/SDP/SFG/WSN vs ESPN TB/KC/SD/SF/WSH.
# Safe only while no code is a prefix of ANOTHER team's code -- checked here for every spelling in use.
MLB_CODES = {"ARI": ["ARI", "AZ"], "ATL": ["ATL"], "BAL": ["BAL"], "BOS": ["BOS"], "CHC": ["CHC"], "CHW": ["CHW", "CWS"],
             "CIN": ["CIN"], "CLE": ["CLE"], "COL": ["COL"], "DET": ["DET"], "HOU": ["HOU"], "KC": ["KC", "KCR"],
             "LAA": ["LAA"], "LAD": ["LAD"], "MIA": ["MIA"], "MIL": ["MIL"], "MIN": ["MIN"], "NYM": ["NYM"],
             "NYY": ["NYY"], "OAK": ["OAK", "ATH"], "PHI": ["PHI"], "PIT": ["PIT"], "SD": ["SD", "SDP"],
             "SEA": ["SEA"], "SF": ["SF", "SFG"], "STL": ["STL"], "TB": ["TB", "TBR"], "TEX": ["TEX"],
             "TOR": ["TOR"], "WSH": ["WSH", "WSN"]}


def test_mlb_prefix_rule_has_no_cross_team_collision():
    assert len(MLB_CODES) == 30
    for a, sa in MLB_CODES.items():
        for b, sb in MLB_CODES.items():
            for x in sa:
                for y in sb:
                    g = {"away_abbrev": y, "home_abbrev": "ZZZ"}
                    hit = T._mlb_same_game(f"{x} @ zzz", g)
                    if a != b:
                        assert not hit, (x, y)
