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

# Add a club here (and allow its host in the network settings) to use its report.
OFFICIAL_SITES = {
    "CHI": "https://www.chicagobears.com",
}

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
        out, seen = [], set()
        for team in self.teams:
            page = self.fetch(f"{OFFICIAL_SITES[team]}/team/injury-report/week/REG-{week}")
            for inj in parse_injury_report(page):
                if inj.key not in seen:
                    seen.add(inj.key)
                    out.append(inj)
        return out


def parse_injury_report(page: str) -> list[Injury]:
    out = []
    for club, table in _TABLE.findall(page):
        team = canonical_team(_html.unescape(club))
        if not team:
            continue
        rows = [[_text(c) for c in _CELL.findall(r)] for r in _ROW.findall(table)]
        if not rows:
            continue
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
    return out
