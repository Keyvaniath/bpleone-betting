"""
EdgeStat -- explicit team alias tables for game matching (2026-12-26 audit).

WHY: the ledger's game matcher (all_picks_tracker._find_nhl_game, also used for NBA / WNBA moneylines) matched
teams by SUBSTRING: a game's abbreviation inside the pick's team name counted as the same team. "LA" sits inside
"New York IsLAnders" and "PhiLAdelphia Flyers", "TOR" inside "OTTawa SenaTORs", "FLA" inside "Calgary FLAmes":
an NYI @ NYR puck line dated 10/22 (no such game) was graded off LA @ NYI, a COL @ OTT puck line off COL @ TOR,
an LA @ OTT moneyline off PHI @ OTT. The basketball team-total matcher had the same flaw on the whole
'AWY @ HOM' string ("lal @ la" is inside "lal @ lac").

HOW: every spelling a pick or a feed uses for a team -- the codes (ESPN's and the models' variants: LA/LAK,
NJ/NJD, SJ/SJS, TB/TBL, VGK/VEG, UTA/UTAH, NYK/NY, GSW/GS, SAS/SA, NOP/NO, WSH/WAS, PHX/PHO ...), the full name,
the nickname and the city where the city is unique in its league -- maps to ONE canonical code per league, and two
teams are the same only when their canonical codes are equal. A spelling that is not in the table never matches by
part: team_key() returns None and the caller compares whole normalized strings instead.

python/tests/test_team_aliases.py checks, for every NHL (32) and NBA (30) team (and WNBA), that every alias of team
X resolves to X and to no other team of the same league.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Dict, Optional

# canonical code (ESPN's) -> every spelling seen for that team. Cities appear only where unique in the league
# (no bare "New York" / "Los Angeles" in the NHL or NBA).
NHL_TEAMS: Dict[str, tuple] = {
    "ANA": ("ANA", "Anaheim Ducks", "Ducks", "Anaheim"),
    "BOS": ("BOS", "Boston Bruins", "Bruins", "Boston"),
    "BUF": ("BUF", "Buffalo Sabres", "Sabres", "Buffalo"),
    "CAR": ("CAR", "Carolina Hurricanes", "Hurricanes", "Carolina", "Canes"),
    "CBJ": ("CBJ", "CLB", "Columbus Blue Jackets", "Blue Jackets", "Columbus"),
    "CGY": ("CGY", "CAL", "Calgary Flames", "Flames", "Calgary"),
    "CHI": ("CHI", "Chicago Blackhawks", "Blackhawks", "Chicago"),
    "COL": ("COL", "Colorado Avalanche", "Avalanche", "Colorado"),
    "DAL": ("DAL", "Dallas Stars", "Stars", "Dallas"),
    "DET": ("DET", "Detroit Red Wings", "Red Wings", "Detroit"),
    "EDM": ("EDM", "Edmonton Oilers", "Oilers", "Edmonton"),
    "FLA": ("FLA", "FLO", "Florida Panthers", "Panthers", "Florida"),
    "LA": ("LA", "LAK", "Los Angeles Kings", "LA Kings", "L.A. Kings", "Kings"),
    "MIN": ("MIN", "Minnesota Wild", "Wild", "Minnesota"),
    "MTL": ("MTL", "MON", "Montreal Canadiens", "Montréal Canadiens", "Canadiens", "Montreal", "Habs"),
    "NJ": ("NJ", "NJD", "New Jersey Devils", "Devils", "New Jersey"),
    "NSH": ("NSH", "NAS", "Nashville Predators", "Predators", "Nashville"),
    "NYI": ("NYI", "New York Islanders", "NY Islanders", "Islanders"),
    "NYR": ("NYR", "New York Rangers", "NY Rangers", "Rangers"),
    "OTT": ("OTT", "Ottawa Senators", "Senators", "Ottawa"),
    "PHI": ("PHI", "Philadelphia Flyers", "Flyers", "Philadelphia"),
    "PIT": ("PIT", "Pittsburgh Penguins", "Penguins", "Pittsburgh"),
    "SEA": ("SEA", "Seattle Kraken", "Kraken", "Seattle"),
    "SJ": ("SJ", "SJS", "San Jose Sharks", "Sharks", "San Jose"),
    "STL": ("STL", "St. Louis Blues", "St Louis Blues", "Saint Louis Blues", "Blues", "St. Louis", "St Louis"),
    "TB": ("TB", "TBL", "Tampa Bay Lightning", "Lightning", "Tampa Bay", "Tampa"),
    "TOR": ("TOR", "Toronto Maple Leafs", "Maple Leafs", "Leafs", "Toronto"),
    "UTA": ("UTA", "UTAH", "UHC", "Utah Mammoth", "Mammoth", "Utah Hockey Club", "Utah HC", "Utah"),
    "VAN": ("VAN", "Vancouver Canucks", "Canucks", "Vancouver"),
    "VGK": ("VGK", "VEG", "LV", "Vegas Golden Knights", "Golden Knights", "Vegas"),
    "WPG": ("WPG", "WIN", "Winnipeg Jets", "Jets", "Winnipeg"),
    "WSH": ("WSH", "WAS", "Washington Capitals", "Capitals", "Caps", "Washington"),
}

NBA_TEAMS: Dict[str, tuple] = {
    "ATL": ("ATL", "Atlanta Hawks", "Hawks", "Atlanta"),
    "BOS": ("BOS", "Boston Celtics", "Celtics", "Boston"),
    "BKN": ("BKN", "BRK", "BKLN", "Brooklyn Nets", "Nets", "Brooklyn"),
    "CHA": ("CHA", "CHO", "Charlotte Hornets", "Hornets", "Charlotte"),
    "CHI": ("CHI", "Chicago Bulls", "Bulls", "Chicago"),
    "CLE": ("CLE", "Cleveland Cavaliers", "Cavaliers", "Cavs", "Cleveland"),
    "DAL": ("DAL", "Dallas Mavericks", "Mavericks", "Mavs", "Dallas"),
    "DEN": ("DEN", "Denver Nuggets", "Nuggets", "Denver"),
    "DET": ("DET", "Detroit Pistons", "Pistons", "Detroit"),
    "GS": ("GS", "GSW", "Golden State Warriors", "Warriors", "Golden State"),
    "HOU": ("HOU", "Houston Rockets", "Rockets", "Houston"),
    "IND": ("IND", "Indiana Pacers", "Pacers", "Indiana"),
    # ESPN's NBA feed and the slate write the Clippers as LAC or LA (the Lakers are always LAL).
    "LAC": ("LAC", "LA", "LA Clippers", "Los Angeles Clippers", "L.A. Clippers", "Clippers"),
    "LAL": ("LAL", "Los Angeles Lakers", "LA Lakers", "L.A. Lakers", "Lakers"),
    "MEM": ("MEM", "Memphis Grizzlies", "Grizzlies", "Memphis"),
    "MIA": ("MIA", "Miami Heat", "Heat", "Miami"),
    "MIL": ("MIL", "Milwaukee Bucks", "Bucks", "Milwaukee"),
    "MIN": ("MIN", "Minnesota Timberwolves", "Timberwolves", "Wolves", "Minnesota"),
    "NO": ("NO", "NOP", "NOR", "New Orleans Pelicans", "Pelicans", "New Orleans"),
    "NY": ("NY", "NYK", "New York Knicks", "NY Knicks", "Knicks"),
    "OKC": ("OKC", "Oklahoma City Thunder", "Thunder", "Oklahoma City"),
    "ORL": ("ORL", "Orlando Magic", "Magic", "Orlando"),
    "PHI": ("PHI", "Philadelphia 76ers", "76ers", "Sixers", "Philadelphia"),
    "PHX": ("PHX", "PHO", "Phoenix Suns", "Suns", "Phoenix"),
    "POR": ("POR", "Portland Trail Blazers", "Trail Blazers", "Blazers", "Portland"),
    "SAC": ("SAC", "Sacramento Kings", "Kings", "Sacramento"),
    "SA": ("SA", "SAS", "San Antonio Spurs", "Spurs", "San Antonio"),
    "TOR": ("TOR", "Toronto Raptors", "Raptors", "Toronto"),
    "UTAH": ("UTAH", "UTA", "Utah Jazz", "Jazz", "Utah"),
    "WSH": ("WSH", "WAS", "Washington Wizards", "Wizards", "Washington"),
}

WNBA_TEAMS: Dict[str, tuple] = {
    "ATL": ("ATL", "Atlanta Dream", "Dream", "Atlanta"),
    "CHI": ("CHI", "Chicago Sky", "Sky", "Chicago"),
    "CON": ("CON", "CONN", "Connecticut Sun", "Sun", "Connecticut"),
    "DAL": ("DAL", "Dallas Wings", "Wings", "Dallas"),
    "GS": ("GS", "GSV", "GOL", "Golden State Valkyries", "Valkyries", "Golden State"),
    "IND": ("IND", "Indiana Fever", "Fever", "Indiana"),
    "LA": ("LA", "LAS", "Los Angeles Sparks", "LA Sparks", "Sparks", "Los Angeles"),
    "LV": ("LV", "LVA", "Las Vegas Aces", "Aces", "Las Vegas"),
    "MIN": ("MIN", "Minnesota Lynx", "Lynx", "Minnesota"),
    "NY": ("NY", "NYL", "New York Liberty", "Liberty", "New York"),
    "PHX": ("PHX", "PHO", "Phoenix Mercury", "Mercury", "Phoenix"),
    "POR": ("POR", "Portland Fire", "Fire", "Portland"),
    "SEA": ("SEA", "Seattle Storm", "Storm", "Seattle"),
    "TOR": ("TOR", "Toronto Tempo", "Tempo", "Toronto"),
    "WSH": ("WSH", "WAS", "Washington Mystics", "Mystics", "Washington"),
}

LEAGUES: Dict[str, Dict[str, tuple]] = {"NHL": NHL_TEAMS, "NBA": NBA_TEAMS, "WNBA": WNBA_TEAMS}


def norm_team(s) -> str:
    """Lowercase, accents and punctuation dropped, single spaces: 'Montréal Canadiens' -> 'montreal canadiens',
    'St. Louis Blues' -> 'st louis blues', 'LA ' -> 'la'."""
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9]+", " ", s.lower().replace(".", ""))
    return s.strip()


def _build() -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for lg, teams in LEAGUES.items():
        idx: Dict[str, str] = {}
        for code, aliases in teams.items():
            for a in aliases + (code,):
                k = norm_team(a)
                if idx.get(k, code) != code:
                    raise ValueError(f"{lg} alias {a!r} names two teams ({idx[k]}, {code})")
                idx[k] = code
        out[lg] = idx
    return out


_INDEX = _build()


def team_key(league, s) -> Optional[str]:
    """Canonical code of the team `s` names in `league` (NHL / NBA / WNBA), or None when `s` is not a known
    spelling (never a partial match)."""
    idx = _INDEX.get(str(league or "").upper())
    if idx is None:
        return None
    return idx.get(norm_team(s))


def same_team(league, pick_side, abbrev, name=None) -> bool:
    """True when a pick's side (`pick_side`: code, full name or nickname) names the feed team given by its
    `abbrev` and/or full `name`. Known spellings compare by canonical code; when either side is unknown to the
    table (exhibition teams, a new franchise) only a whole-string match of the normalized names counts."""
    k = team_key(league, pick_side)
    gk = team_key(league, abbrev) or team_key(league, name)
    if k and gk:
        return k == gk
    if k or gk:
        return False
    n = norm_team(pick_side)
    return bool(n) and n in {norm_team(abbrev), norm_team(name)} - {""}
