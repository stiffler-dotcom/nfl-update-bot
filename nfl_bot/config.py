"""Settings. Override with environment variables."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .teams import canonical_team


def _teams_from_env(var: str = "NFL_BOT_TEAMS", default: str = "CHI") -> set[str]:
    raw = os.environ.get(var, default)
    teams = {canonical_team(t) for t in raw.split(",") if t.strip()}
    teams.discard(None)
    return teams or {canonical_team(t) for t in default.split(",")}


def _rank_teams_from_env() -> set[str]:
    return _teams_from_env("NFL_BOT_RANK_TEAMS", "CHI,DET,GB,MIN")


@dataclass
class Config:
    # Teams whose games, injuries and players the bot follows. Start: Chicago Bears.
    teams: set[str] = field(default_factory=_teams_from_env)
    # Teams whose weekly player rankings and rank history are published
    # (the Rankings tab). Default: the Bears' division, the NFC North.
    rank_teams: set[str] = field(default_factory=_rank_teams_from_env)

    @property
    def ranked(self) -> set[str]:
        return self.teams | self.rank_teams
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
