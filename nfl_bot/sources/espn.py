"""ESPN public site API: games/scores, injuries, and box-score player stats."""
from __future__ import annotations

from ..http import get_json
from ..models import (FINAL, IN_PROGRESS, POSTPONED, SCHEDULED, STAT_FIELDS, Game, Injury,
                      PlayerStats, POSITIONS, norm_injury_status)
from ..teams import canonical_team
from . import to_int, to_utc_iso

BASE = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"


class ESPNSource:
    name = "ESPN"

    def __init__(self, fetch=get_json):
        self.fetch = fetch

    # ---- schedule / scores -------------------------------------------------
    def current_week(self) -> tuple[int, int]:
        data = self.fetch(f"{BASE}/scoreboard")
        return int(data["season"]["year"]), int(data["week"]["number"])

    def games(self, season: int, week: int) -> list[Game]:
        data = self.fetch(f"{BASE}/scoreboard?seasontype=2&week={week}&dates={season}")
        return parse_scoreboard(data, season, week)

    # ---- injuries ----------------------------------------------------------
    def injuries(self) -> list[Injury]:
        return parse_injuries(self.fetch(f"{BASE}/injuries"))

    # ---- player stats (from each finished game's box score) ---------------
    def player_stats(self, season: int, week: int, teams: set[str] | None = None) -> list[PlayerStats]:
        out: list[PlayerStats] = []
        for g in self.games(season, week):
            if teams and g.home not in teams and g.away not in teams:
                continue
            if g.status == FINAL and g.source_id:
                summary = self.fetch(f"{BASE}/summary?event={g.source_id}")
                out.extend(p for p in parse_boxscore(summary, season, week)
                           if not teams or p.team in teams)
        return out


def _status(comp_status: dict) -> str:
    t = comp_status.get("type", {})
    if "POSTPONED" in (t.get("name") or "") or "CANCELED" in (t.get("name") or ""):
        return POSTPONED
    return {"pre": SCHEDULED, "in": IN_PROGRESS, "post": FINAL}.get(t.get("state"), SCHEDULED)


def parse_scoreboard(data: dict, season: int, week: int) -> list[Game]:
    games = []
    for ev in data.get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        teams = {c.get("homeAway"): c for c in comp.get("competitors", [])}
        if "home" not in teams or "away" not in teams:
            continue
        status = _status(ev.get("status") or comp.get("status") or {})
        home = canonical_team(teams["home"]["team"].get("abbreviation"))
        away = canonical_team(teams["away"]["team"].get("abbreviation"))
        if not home or not away:
            continue
        live = status in (IN_PROGRESS, FINAL)
        games.append(Game(
            season=season, week=int((ev.get("week") or {}).get("number", week)),
            home=home, away=away, kickoff=to_utc_iso(ev.get("date")), status=status,
            home_score=to_int(teams["home"].get("score")) if live else None,
            away_score=to_int(teams["away"].get("score")) if live else None,
            detail=((ev.get("status") or {}).get("type") or {}).get("shortDetail", ""),
            source_id=str(ev.get("id", "")),
        ))
    return games


def parse_injuries(data: dict) -> list[Injury]:
    out = []
    for team_block in data.get("injuries", []):
        team = canonical_team(team_block.get("displayName"))
        for inj in team_block.get("injuries", []):
            ath = inj.get("athlete") or {}
            t = team or canonical_team(((ath.get("team") or {}).get("abbreviation")))
            status = norm_injury_status(inj.get("status"))
            if not t or not status or not ath.get("displayName"):
                continue
            details = inj.get("details") or {}
            out.append(Injury(
                player=ath["displayName"], team=t,
                position=((ath.get("position") or {}).get("abbreviation") or ""),
                status=status,
                detail=details.get("type") or inj.get("shortComment", "")[:60],
            ))
    return out


_KEYMAP = {
    "passing": {"passingYards": "pass_yds", "passingTouchdowns": "pass_td", "interceptions": "pass_int"},
    "rushing": {"rushingYards": "rush_yds", "rushingTouchdowns": "rush_td"},
    "receiving": {"receptions": "rec", "receivingYards": "rec_yds", "receivingTouchdowns": "rec_td"},
    "fumbles": {"fumblesLost": "fum_lost"},
}


def parse_boxscore(summary: dict, season: int, week: int) -> list[PlayerStats]:
    players: dict[tuple, PlayerStats] = {}
    for team_block in (summary.get("boxscore") or {}).get("players", []):
        team = canonical_team((team_block.get("team") or {}).get("abbreviation"))
        if not team:
            continue
        for cat in team_block.get("statistics", []):
            mapping = _KEYMAP.get(cat.get("name"))
            if not mapping:
                continue
            keys = cat.get("keys") or []
            for row in cat.get("athletes", []):
                ath = row.get("athlete") or {}
                name = ath.get("displayName")
                if not name:
                    continue
                pos = ((ath.get("position") or {}).get("abbreviation") or "")
                rec = players.setdefault((team, name), PlayerStats(season, week, name, team, pos, {}))
                if pos and not rec.position:
                    rec.position = pos
                for k, v in zip(keys, row.get("stats", [])):
                    if k in mapping:
                        rec.stats[mapping[k]] = to_int(str(v).replace(",", "")) or 0
    # Lines with no offensive production (e.g. a defender's fumble recovery) are dropped,
    # as Sleeper drops them too, so they don't show up as one-source records.
    return [p for p in players.values()
            if (not p.position or p.position in POSITIONS) and any(p.get(f) for f in STAT_FIELDS)]
