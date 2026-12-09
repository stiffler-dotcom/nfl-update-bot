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

# Divisions shown on the Rankings tab, in display order within each.
DIVISIONS = {
    "NFC North": ["CHI", "DET", "GB", "MIN"],
    "NFC East": ["DAL", "NYG", "PHI", "WAS"],
    "NFC South": ["ATL", "CAR", "NO", "TB"],
    "NFC West": ["ARI", "LAR", "SF", "SEA"],
    "AFC North": ["BAL", "CIN", "CLE", "PIT"],
    "AFC East": ["BUF", "MIA", "NE", "NYJ"],
    "AFC South": ["HOU", "IND", "JAX", "TEN"],
    "AFC West": ["DEN", "KC", "LV", "LAC"],
}


def conference(team: str) -> str:
    return next(d.split()[0] for d, ts in DIVISIONS.items() if team in ts)


def div_scope(name: str) -> str:
    """Player-ranking scope for one division's combined list, e.g. "DIV:NFC North"."""
    return "DIV:" + name


def canonical_division(value: str) -> str | None:
    key = " ".join(value.split()).lower()
    return next((d for d in DIVISIONS if d.lower() == key), None)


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
