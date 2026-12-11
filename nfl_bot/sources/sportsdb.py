"""TheSportsDB: an independent second source for schedule and scores."""
from __future__ import annotations

import os

from ..http import get_json
from ..models import FINAL, IN_PROGRESS, POSTPONED, SCHEDULED, Game
from ..teams import canonical_team
from . import to_int, to_utc_iso

NFL_LEAGUE_ID = 4391
# TheSportsDB numbers postseason rounds this way; the bot stores them as weeks 19-23.
POST_ROUNDS = {19: 160, 20: 125, 21: 150, 23: 200}
_FINAL = {"ft", "aot", "match finished", "finished", "final", "aet"}
_SCHEDULED = {"ns", "not started", "", "tbd", "time to be defined"}
_POSTPONED = {"pst", "postponed", "canc", "cancelled", "abd"}


class SportsDBSource:
    name = "TheSportsDB"
    tier = "tertiary"

    def __init__(self, fetch=get_json, api_key: str | None = None):
        self.fetch = fetch
        self.key = api_key or os.environ.get("SPORTSDB_API_KEY", "123")  # "123" is the free test key

    def games(self, season: int, week: int) -> list[Game]:
        rnd = week if week <= 18 else POST_ROUNDS.get(week)
        if rnd is None:
            return []           # week 22 is the Pro Bowl break: no games
        url = (f"https://www.thesportsdb.com/api/v1/json/{self.key}/eventsround.php"
               f"?id={NFL_LEAGUE_ID}&r={rnd}&s={season}")
        out = parse_events(self.fetch(url), season, week)
        if week > 18:
            for g in out:
                g.week = week
        return out


def parse_events(data: dict, season: int, week: int) -> list[Game]:
    games = []
    for ev in (data or {}).get("events") or []:
        home, away = canonical_team(ev.get("strHomeTeam")), canonical_team(ev.get("strAwayTeam"))
        if not home or not away:
            continue
        hs, as_ = to_int(ev.get("intHomeScore")), to_int(ev.get("intAwayScore"))
        raw = (ev.get("strStatus") or "").strip().lower()
        if raw in _POSTPONED or ev.get("strPostponed") == "yes":
            status = POSTPONED
        elif raw in _FINAL:
            status = FINAL
        elif raw in _SCHEDULED and hs is None:
            status = SCHEDULED
        else:
            status = IN_PROGRESS
        kickoff = ev.get("strTimestamp") or (
            f"{ev.get('dateEvent')}T{ev.get('strTime') or '00:00:00'}" if ev.get("dateEvent") else "")
        live = status in (IN_PROGRESS, FINAL)
        games.append(Game(
            season=season, week=to_int(ev.get("intRound")) or week, home=home, away=away,
            kickoff=to_utc_iso(kickoff), status=status,
            home_score=hs if live else None, away_score=as_ if live else None,
            source_id=str(ev.get("idEvent", "")),
        ))
    return games
