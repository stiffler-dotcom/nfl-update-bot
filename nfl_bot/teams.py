"""Canonical NFL team abbreviations, so different sources can be matched."""
from __future__ import annotations

TEAMS = {
    "ARI": "Arizona Cardinals", "ATL": "Atlanta Falcons", "BAL": "Baltimore Ravens",
    "BUF": "Buffalo Bills", "CAR": "Carolina Panthers", "CHI": "Chicago Bears",
    "CIN": "Cincinnati Bengals", "CLE": "Cleveland Browns", "DAL": "Dallas Cowboys",
    "DEN": "Denver Broncos", "DET": "Detroit Lions", "GB": "Green Bay Packers",
    "HOU": "Houston Texans", "IND": "Indianapolis Colts", "JAX": "Jacksonville Jaguars",
    "KC": "Kansas City Chiefs", "LV": "Las Vegas Raiders", "LAC": "Los Angeles Chargers",
    "LAR": "Los Angeles Rams", "MIA": "Miami Dolphins", "MIN": "Minnesota Vikings",
    "NE": "New England Patriots", "NO": "New Orleans Saints", "NYG": "New York Giants",
    "NYJ": "New York Jets", "PHI": "Philadelphia Eagles", "PIT": "Pittsburgh Steelers",
    "SF": "San Francisco 49ers", "SEA": "Seattle Seahawks", "TB": "Tampa Bay Buccaneers",
    "TEN": "Tennessee Titans", "WAS": "Washington Commanders",
}

_ALIASES = {
    "WSH": "WAS", "JAC": "JAX", "LA": "LAR", "STL": "LAR", "OAK": "LV", "LVR": "LV",
    "SD": "LAC", "GNB": "GB", "KAN": "KC", "NWE": "NE", "NOR": "NO", "SFO": "SF",
    "TAM": "TB", "ARZ": "ARI", "BLT": "BAL", "CLV": "CLE", "HST": "HOU",
}

_BY_NAME = {}
for _abbr, _name in TEAMS.items():
    _BY_NAME[_name.lower()] = _abbr
    _BY_NAME[_name.split()[-1].lower()] = _abbr  # nickname, e.g. "chiefs"
_BY_NAME["washington"] = "WAS"


def canonical_team(value: str | None) -> str | None:
    """Map an abbreviation, alias, full name or nickname to a canonical abbreviation."""
    if not value:
        return None
    raw = value.strip()
    up = raw.upper()
    if up in TEAMS:
        return up
    if up in _ALIASES:
        return _ALIASES[up]
    return _BY_NAME.get(raw.lower())
