"""Settings. Override with environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .teams import DIVISIONS, TEAMS, canonical_division, canonical_team


def _teams_from_env(var: str = "NFL_BOT_TEAMS", default: str = "CHI") -> set[str]:
    raw = os.environ.get(var, default)
    teams = {canonical_team(t) for t in raw.split(",") if t.strip()}
    teams.discard(None)
    return teams or {canonical_team(t) for t in default.split(",")}


def _rank_divisions_from_env() -> list[str]:
    raw = os.environ.get("NFL_BOT_RANK_DIVISIONS", "ALL")
    if raw.strip().upper() == "ALL":
        return list(DIVISIONS)
    out = []
    for part in raw.split(","):
        d = canonical_division(part) if part.strip() else None
        if d and d not in out:
            out.append(d)
    return out or ["NFC North"]


def _ticker_teams_from_env() -> set[str]:
    raw = os.environ.get("NFL_BOT_TICKER_TEAMS", "ALL")
    if raw.strip().upper() == "ALL":
        return set(TEAMS)
    return _teams_from_env("NFL_BOT_TICKER_TEAMS", "CHI")


def _rank_teams_from_env() -> set[str]:
    # Extra single teams to rank besides whole divisions (default none).
    raw = os.environ.get("NFL_BOT_RANK_TEAMS", "")
    teams = {canonical_team(t) for t in raw.split(",") if t.strip()}
    teams.discard(None)
    return teams


@dataclass
class Config:
    # Teams whose games, injuries and players the bot follows. Start: Chicago Bears.
    teams: set[str] = field(default_factory=_teams_from_env)
    # Teams the website's update bar covers (scores, injuries, rankings), one feed
    # per team so each visitor's favorite team can be featured. Default: all 32.
    ticker_teams: set[str] = field(default_factory=_ticker_teams_from_env)
    # Divisions whose weekly player rankings and rank history are published
    # (the Rankings tab). Default: all eight.
    rank_divisions: list[str] = field(default_factory=_rank_divisions_from_env)
    rank_teams: set[str] = field(default_factory=_rank_teams_from_env)

    @property
    def ranked(self) -> set[str]:
        div_teams = {t for d in self.rank_divisions for t in DIVISIONS[d]}
        return self.teams | self.rank_teams | div_teams

    @property
    def covered(self) -> set[str]:
        """Teams whose injuries and update-bar items are checked."""
        return self.teams | self.ticker_teams
    data_dir: Path = Path(os.environ.get("NFL_BOT_DATA", "data"))
    output_dir: Path = Path(os.environ.get("NFL_BOT_OUTPUT", "output"))
    upcoming_days: int = 7                 # how far ahead "upcoming game" items look
    kickoff_tolerance_min: int = 10        # sources may differ slightly on kickoff time
    daily_hour_et: int = 9                 # daily full check at 9:00 ET
    weekly_weekday: int = 1                # rankings on Tuesday (Mon=0)
    # Official club injury reports are posted by ~4 PM ET. Wednesday by default;
    # add 4 (Friday) for the official game designations, e.g. (2, 4).
    injury_report_weekdays: tuple = (2,)
    injury_report_hour_et: int = 17
    live_poll_minutes: int = 5             # score refresh while a followed game is live

    @property
    def db_path(self) -> Path:
        return self.data_dir / "nfl_bot.sqlite3"
