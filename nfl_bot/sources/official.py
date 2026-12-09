"""Official team websites: the club's own weekly injury report.

Every NFL club site runs on the same platform, so one parser covers them all.
The page has one table per club in that week's game (the team and its opponent):
Player | Position | Injury | practice days... | Game Status.
"""
from __future__ import annotations

import html as _html
import re

from ..http import get_text
from ..models import Injury, norm_injury_status
from ..teams import canonical_team

# Every club's own site (each host must be allowed in the environment's network settings).
OFFICIAL_SITES = {t: f"https://www.{h}.com" for t, h in {
    "ARI": "azcardinals", "ATL": "atlantafalcons", "BAL": "baltimoreravens", "BUF": "buffalobills",
    "CAR": "panthers", "CHI": "chicagobears", "CIN": "bengals", "CLE": "clevelandbrowns",
    "DAL": "dallascowboys", "DEN": "denverbroncos", "DET": "detroitlions", "GB": "packers",
    "HOU": "houstontexans", "IND": "colts", "JAX": "jaguars", "KC": "chiefs",
    "LV": "raiders", "LAC": "chargers", "LAR": "therams", "MIA": "miamidolphins",
    "MIN": "vikings", "NE": "patriots", "NO": "neworleanssaints", "NYG": "giants",
    "NYJ": "newyorkjets", "PHI": "philadelphiaeagles", "PIT": "steelers", "SF": "49ers",
    "SEA": "seahawks", "TB": "buccaneers", "TEN": "tennesseetitans", "WAS": "commanders",
}.items()}

_TABLE = re.compile(r'nfl-o-injury-report__club-name">\s*([^<]+?)\s*<.*?(<table.*?</table>)', re.S)
_ROW = re.compile(r"<tr.*?</tr>", re.S)
_CELL = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.S)


def _text(cell: str) -> str:
    return " ".join(_html.unescape(re.sub(r"<[^>]+>", " ", cell)).split())


class OfficialSiteSource:
    name = "Official team site"

    def __init__(self, teams: set[str], week_fn, fetch=get_text):
        self.teams = [t for t in teams if t in OFFICIAL_SITES]
        self.week_fn = week_fn          # returns (season, week)
        self.fetch = fetch

    def injuries(self) -> list[Injury]:
        _, week = self.week_fn()
        out, seen, done, failed = [], set(), set(), []
        for team in sorted(self.teams):
            if team in done:
                continue              # already on the opponent's page (each page has both clubs)
            try:
                page = self.fetch(f"{OFFICIAL_SITES[team]}/team/injury-report/week/REG-{week}")
            except Exception as err:  # one club's site being down must not drop the others
                failed.append(f"{team}: {err}")
                continue
            for club, injuries in parse_injury_report_by_club(page).items():
                done.add(club)
                for inj in injuries:
                    if inj.key not in seen:
                        seen.add(inj.key)
                        out.append(inj)
        if failed and not out:
            raise RuntimeError("no official team site answered: " + "; ".join(failed[:3]))
        return out


def parse_injury_report(page: str) -> list[Injury]:
    return [i for injuries in parse_injury_report_by_club(page).values() for i in injuries]


def parse_injury_report_by_club(page: str) -> dict[str, list[Injury]]:
    """Each club on the page, with its designated players (a club can have none)."""
    by_club: dict[str, list[Injury]] = {}
    for club, table in _TABLE.findall(page):
        team = canonical_team(_html.unescape(club))
        if not team:
            continue
        rows = [[_text(c) for c in _CELL.findall(r)] for r in _ROW.findall(table)]
        if not rows:
            continue
        out = by_club.setdefault(team, [])
        head = [h.lower() for h in rows[0]]
        try:
            i_name, i_pos, i_inj = head.index("player"), head.index("position"), head.index("injury")
            i_status = head.index("game status")
        except ValueError:
            continue
        practice = [i for i, h in enumerate(head) if h[:3] in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")]
        for r in rows[1:]:
            if len(r) <= i_status:
                continue
            status = norm_injury_status(r[i_status])
            if not status:
                continue  # "(-)" = no game designation: expected to play
            prac = " ".join(f"{head[i][:3].title()} {r[i]}" for i in practice if r[i])
            detail = r[i_inj] + (f"; practice: {prac}" if prac else "")
            out.append(Injury(player=r[i_name], team=team, position=r[i_pos], status=status, detail=detail))
    return by_club
