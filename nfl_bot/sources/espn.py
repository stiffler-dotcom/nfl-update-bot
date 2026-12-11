"""ESPN public site API: games/scores, injuries, and box-score player stats."""
from __future__ import annotations

from ..http import get_json
from ..models import (DST_FIELDS, FINAL, IN_PROGRESS, K_FIELDS, POSTPONED, SCHEDULED, STAT_FIELDS, Game,
                      Injury, PlayerStats, POSITIONS, norm_injury_status)
import re

from ..teams import TEAMS, canonical_team
from . import to_int, to_utc_iso

BASE = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"


class ESPNSource:
    name = "ESPN"
    tier = "secondary"

    def __init__(self, fetch=get_json):
        self.fetch = fetch

    # ---- schedule / scores -------------------------------------------------
    def current_week(self) -> tuple[int, int]:
        data = self.fetch(f"{BASE}/scoreboard")
        week = int(data["week"]["number"])
        if int((data.get("season") or {}).get("type") or 2) == 3:
            week += 18              # postseason weeks 1-5 are stored as weeks 19-23
        return int(data["season"]["year"]), week

    def games(self, season: int, week: int) -> list[Game]:
        if week > 18:               # postseason: 19 Wild Card, 20 Divisional, 21 Conference, 23 Super Bowl
            data = self.fetch(f"{BASE}/scoreboard?seasontype=3&week={week - 18}&dates={season}")
            out = parse_scoreboard(data, season, week)
            for g in out:
                g.week = week
            return out
        data = self.fetch(f"{BASE}/scoreboard?seasontype=2&week={week}&dates={season}")
        return parse_scoreboard(data, season, week)

    # ---- standings (playoff seeds and clinch marks) ------------------------
    def standings(self, season: int) -> dict:
        data = self.fetch(f"https://site.api.espn.com/apis/v2/sports/football/nfl/standings?season={season}")
        return parse_standings(data)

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
    out = [p for p in players.values()
           if (not p.position or p.position in POSITIONS) and any(p.get(f) for f in STAT_FIELDS)]
    return out + parse_kickers(summary, season, week) + parse_defenses(summary, season, week)


def _pair(v) -> tuple[int, int]:
    """'3/4' -> (3, 4)."""
    a, _, b = str(v).partition("/")
    return (to_int(a) or 0, to_int(b) or 0)


# Non-offensive touchdowns: any return (kickoff, punt, interception, fumble,
# blocked kick, "return of blocked punt") or a fumble recovered in the end zone.
_DEF_TD = re.compile(r"\b(return|fumble recovery|blocked)\b", re.I)
_FG = re.compile(r"^(.*?)\s+(\d+)\s+Yd\s+Field\s+Goal", re.I)


def parse_kickers(summary: dict, season: int, week: int) -> list[PlayerStats]:
    """Kicking lines; field-goal distances come from the game's scoring plays."""
    dist: dict[tuple, list[int]] = {}
    for sp in summary.get("scoringPlays") or []:
        m = _FG.match(sp.get("text") or "")
        team = canonical_team((sp.get("team") or {}).get("abbreviation"))
        if m and team and ((sp.get("type") or {}).get("abbreviation") == "FG"):
            dist.setdefault((team, m.group(1).strip().lower()), []).append(int(m.group(2)))
    out = []
    for team_block in (summary.get("boxscore") or {}).get("players", []):
        team = canonical_team((team_block.get("team") or {}).get("abbreviation"))
        for cat in team_block.get("statistics", []):
            if cat.get("name") != "kicking" or not team:
                continue
            keys = cat.get("keys") or []
            for row in cat.get("athletes", []):
                name = (row.get("athlete") or {}).get("displayName")
                vals = dict(zip(keys, row.get("stats", [])))
                fgm, fga = _pair(vals.get("fieldGoalsMade/fieldGoalAttempts"))
                xpm, xpa = _pair(vals.get("extraPointsMade/extraPointAttempts"))
                if not name or not (fga or xpa):
                    continue
                d = dist.get((team, name.lower()), [])
                if len(d) != fgm:
                    d = None            # distances unknown: the line can't match and is held
                st = {"fg_miss": fga - fgm, "xp": xpm, "xp_miss": xpa - xpm,
                      "fg_0_39": sum(x < 40 for x in d) if d is not None else -1,
                      "fg_40_49": sum(40 <= x < 50 for x in d) if d is not None else -1,
                      "fg_50": sum(x >= 50 for x in d) if d is not None else -1}
                out.append(PlayerStats(season, week, name, team, "K", st))
    return out


def dst_name(team: str) -> str:
    return TEAMS[team].split()[-1] + " D/ST"


def parse_defenses(summary: dict, season: int, week: int) -> list[PlayerStats]:
    """A defense's line is built from its opponent's team totals (sacks taken,
    interceptions thrown, fumbles lost, total yards) plus its own defensive and
    return touchdowns from the scoring plays."""
    teams = {}
    for t in (summary.get("boxscore") or {}).get("teams", []):
        abbr = canonical_team((t.get("team") or {}).get("abbreviation"))
        if abbr:
            teams[abbr] = {x.get("name"): x.get("displayValue") for x in t.get("statistics", [])}
    # Defensive and special-teams touchdowns, counted from the scoring plays
    # (the box score's team total double-counts some return touchdowns).
    ret_td: dict[str, int] = {}
    safeties: dict[str, int] = {}
    for sp in summary.get("scoringPlays") or []:
        team = canonical_team((sp.get("team") or {}).get("abbreviation"))
        kind = (sp.get("type") or {}).get("abbreviation") or ""
        if not team:
            continue
        if kind == "SF":
            safeties[team] = safeties.get(team, 0) + 1
        elif kind not in ("FG", "PAT") and _DEF_TD.search(sp.get("text") or ""):
            ret_td[team] = ret_td.get(team, 0) + 1
    if len(teams) != 2:
        return []
    out = []
    for team, opp in (tuple(teams), tuple(teams)[::-1]):
        o, me = teams[opp], teams[team]
        st = {"sack": to_int(str(o.get("sacksYardsLost", "0-0")).split("-")[0]) or 0,
              "def_int": to_int(o.get("interceptions")) or 0,
              "fum_rec": to_int(o.get("fumblesLost")) or 0,
              "def_td": ret_td.get(team, 0), "safety": safeties.get(team, 0),
              "yds_allow": to_int(o.get("totalYards")) or 0}
        out.append(PlayerStats(season, week, dst_name(team), team, "DST", st))
    return out


def parse_standings(data: dict) -> dict:
    """{team: {"w","l","t","seed","clincher"}} from ESPN's conference standings."""
    out = {}
    for conf in data.get("children") or []:
        for e in (conf.get("standings") or {}).get("entries") or []:
            team = canonical_team((e.get("team") or {}).get("abbreviation"))
            if not team:
                continue
            st = {x.get("name"): x for x in e.get("stats") or []}
            num = lambda k: to_int((st.get(k) or {}).get("value", (st.get(k) or {}).get("displayValue")))
            out[team] = {"w": num("wins") or 0, "l": num("losses") or 0, "t": num("ties") or 0,
                         "seed": num("playoffSeed"),
                         "clincher": ((st.get("clincher") or {}).get("displayValue") or "").strip().lower()}
    return out
