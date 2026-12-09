"""Normalized records every source adapter must produce."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Game statuses
SCHEDULED, IN_PROGRESS, FINAL, POSTPONED = "scheduled", "in_progress", "final", "postponed"

# Injury statuses (normalized)
OUT_STATUSES = {"Out", "IR", "PUP", "Suspended"}           # player will miss the game
WATCH_STATUSES = {"Doubtful", "Questionable"}               # player may miss the game

STAT_FIELDS = (
    "pass_yds", "pass_td", "pass_int", "rush_yds", "rush_td",
    "rec", "rec_yds", "rec_td", "fum_lost",
)
POSITIONS = ("QB", "RB", "WR", "TE")          # offensive players (rankings use these)
# Kickers: field goals made by distance, misses, extra points.
K_FIELDS = ("fg_0_39", "fg_40_49", "fg_50", "fg_miss", "xp", "xp_miss")
# Team defense / special teams: sacks, takeaways, touchdowns, yards allowed.
# Points allowed comes from the verified final score, not from these lines.
DST_FIELDS = ("sack", "def_int", "fum_rec", "def_td", "safety", "yds_allow")
ALL_STAT_FIELDS = STAT_FIELDS + K_FIELDS + DST_FIELDS
FANTASY_POSITIONS = POSITIONS + ("K", "DST")

_SUFFIX = re.compile(r"\b(jr|sr|ii|iii|iv|v)\b")


def norm_name(name: str) -> str:
    """'A.J. Brown Jr.' -> 'aj brown' so names match across sources."""
    s = name.lower().replace(".", "").replace("'", "").replace("-", " ")
    s = _SUFFIX.sub("", s)
    s = re.sub(r"[^a-z ]", "", s)
    return " ".join(s.split())


def norm_injury_status(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip().lower()
    table = {
        "out": "Out", "o": "Out",
        "doubtful": "Doubtful", "d": "Doubtful",
        "questionable": "Questionable", "q": "Questionable",
        "ir": "IR", "injured reserve": "IR", "injured reserve - designated for return": "IR",
        "pup": "PUP", "physically unable to perform": "PUP",
        "sus": "Suspended", "suspended": "Suspended", "suspension": "Suspended",
    }
    return table.get(s)  # anything else (day-to-day, NA, active) is not shown


@dataclass
class Game:
    season: int
    week: int
    home: str
    away: str
    kickoff: str                 # ISO-8601 UTC
    status: str
    home_score: int | None = None
    away_score: int | None = None
    detail: str = ""             # e.g. "Q3 4:12" (display only, not verified)
    source_id: str = ""          # source's own event id (ESPN uses it for box scores)

    @property
    def key(self) -> str:
        return f"{self.season}-W{self.week}:{self.away}@{self.home}"


@dataclass
class Injury:
    player: str
    team: str
    position: str
    status: str
    detail: str = ""

    @property
    def key(self) -> str:
        return f"{self.team}:{norm_name(self.player)}"


@dataclass
class PlayerStats:
    season: int
    week: int
    player: str
    team: str
    position: str
    stats: dict = field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.season}-W{self.week}:{self.team}:{norm_name(self.player)}"

    def get(self, f: str) -> float:
        return float(self.stats.get(f) or 0)
