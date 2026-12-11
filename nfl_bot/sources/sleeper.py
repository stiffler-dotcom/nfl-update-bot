"""Sleeper API: an independent second source for injuries and weekly player stats."""
from __future__ import annotations

from pathlib import Path

from ..http import get_json
from ..models import POSITIONS, Injury, PlayerStats, norm_injury_status
from .espn import dst_name
from ..teams import canonical_team

BASE = "https://api.sleeper.app/v1"
_STATMAP = {
    "pass_yd": "pass_yds", "pass_td": "pass_td", "pass_int": "pass_int",
    "rush_yd": "rush_yds", "rush_td": "rush_td",
    "rec": "rec", "rec_yd": "rec_yds", "rec_td": "rec_td", "fum_lost": "fum_lost",
}


class SleeperSource:
    name = "Sleeper"
    tier = "tertiary"

    def __init__(self, fetch=get_json, cache_dir: Path | None = None):
        self.fetch = fetch
        self.cache_dir = cache_dir
        self._players = None

    def current_week(self) -> tuple[int, int]:
        st = self.fetch(f"{BASE}/state/nfl")
        week = int(st["week"])
        if st.get("season_type") == "post" and week <= 5:
            week += 18
        return int(st["season"]), week

    def players(self) -> dict:
        # ~5 MB; Sleeper asks clients to fetch it at most once a day.
        if self._players is None:
            cache = self.cache_dir / "sleeper_players.json" if self.cache_dir else None
            if self.fetch is get_json:
                self._players = get_json(f"{BASE}/players/nfl", cache=cache, cache_ttl=86400)
            else:
                self._players = self.fetch(f"{BASE}/players/nfl")
        return self._players

    def injuries(self) -> list[Injury]:
        return parse_injuries(self.players())

    def player_stats(self, season: int, week: int, teams: set[str] | None = None) -> list[PlayerStats]:
        stats = self.fetch(f"{BASE}/stats/nfl/regular/{season}/{week}")
        return [p for p in parse_stats(stats, self.players(), season, week) if not teams or p.team in teams]


def parse_injuries(players: dict) -> list[Injury]:
    out = []
    for p in players.values():
        team = canonical_team(p.get("team"))
        status = norm_injury_status(p.get("injury_status"))
        name = p.get("full_name") or f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()
        if team and status and name:
            detail = p.get("injury_body_part") or ""
            out.append(Injury(player=name, team=team, position=p.get("position") or "",
                              status=status, detail=detail))
    return out


def parse_stats(stats: dict, players: dict, season: int, week: int) -> list[PlayerStats]:
    out = []
    for pid, s in (stats or {}).items():
        p = players.get(pid) or {}
        pos, team = p.get("position"), canonical_team(p.get("team"))
        name = p.get("full_name")
        g = lambda k: int(s.get(k) or 0)
        if pos == "K" and team and name and (g("fga") or g("xpa")):
            out.append(PlayerStats(season, week, name, team, "K", {
                "fg_0_39": g("fgm_0_19") + g("fgm_20_29") + g("fgm_30_39"), "fg_40_49": g("fgm_40_49"),
                "fg_50": g("fgm_50p"), "fg_miss": g("fga") - g("fgm"), "xp": g("xpm"), "xp_miss": g("xpa") - g("xpm")}))
            continue
        if pos == "DEF" and canonical_team(pid) and "yds_allow" in s:
            t = canonical_team(pid)
            out.append(PlayerStats(season, week, dst_name(t), t, "DST", {
                "sack": g("sack"), "def_int": g("int"), "fum_rec": g("fum_rec") + g("def_st_fum_rec"),
                "def_td": g("def_td") + g("def_st_td") + g("st_td"), "safety": g("safe"),
                "yds_allow": g("yds_allow")}))
            continue
        if pos not in POSITIONS or not team or not name:
            continue
        row = {ours: int(s.get(theirs) or 0) for theirs, ours in _STATMAP.items()}
        if any(row.values()):
            out.append(PlayerStats(season, week, name, team, pos, row))
    return out
