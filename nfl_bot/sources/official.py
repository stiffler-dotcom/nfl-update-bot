"""Official team websites: the primary source for schedule, final scores and injuries.

Every NFL club site runs on the same platform, so one parser covers them all.

Injury report (/team/injury-report/week/REG-N): one table per club in that week's
game (the team and its opponent): Player | Position | Injury | practice days... | Game Status.

Schedule (/schedule/): one card per game of that club's season, with the kickoff
(local time with its UTC offset), home and away clubs, and the final score once
played. Live scores are filled in by the page's own script, so a game that has
kicked off but is not final is left out here (ESPN carries live play).
"""
from __future__ import annotations

import html as _html
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from ..http import get_text
from ..models import FINAL, SCHEDULED, Game, Injury, norm_injury_status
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
    tier = "primary"

    def __init__(self, teams: set[str], week_fn, fetch=get_text, cache_seconds: int = 600):
        self.teams = [t for t in teams if t in OFFICIAL_SITES]
        self.week_fn = week_fn          # returns (season, week)
        self.fetch = fetch
        self.cache_seconds = cache_seconds
        self._sched: tuple[float, dict] | None = None   # (fetched at, {key: Game})

    # ---- schedule and final scores ------------------------------------------
    def games(self, season: int, week: int) -> list[Game]:
        """Every game of the week that any club site lists (each club page holds its
        whole season, so the 32 pages are fetched once and reused for 10 minutes)."""
        if week > 18:
            return []                   # postseason: not parsed from club pages yet
        return [g for g in self._schedule().values() if g.season == season and g.week == week]

    def _schedule(self) -> dict:
        if self._sched and time.time() - self._sched[0] < self.cache_seconds:
            return self._sched[1]
        def one(team):
            try:
                return team, parse_schedule(self.fetch(f"{OFFICIAL_SITES[team]}/schedule/")), None
            except Exception as err:    # one club's site being down must not drop the others
                return team, [], err
        with ThreadPoolExecutor(max_workers=8) as pool:
            got = list(pool.map(one, sorted(OFFICIAL_SITES)))
        failed = [f"{t}: {e}" for t, _, e in got if e]
        if len(failed) == len(got):
            raise RuntimeError("no official team site answered: " + "; ".join(failed[:3]))
        games: dict = {}
        for _, rows, _ in got:
            for g in rows:
                have = games.get(g.key)
                if have is None or (g.status == FINAL and have.status != FINAL):
                    games[g.key] = g
                elif have.status == g.status == FINAL and (have.home_score, have.away_score) != (g.home_score, g.away_score):
                    games[g.key] = None         # the two clubs' pages disagree: claim nothing
        out = {k: g for k, g in games.items() if g is not None}
        self._sched = (time.time(), out)
        return out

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


_CARD = re.compile(r'id="([a-z0-9]+)-at-([a-z0-9]+)-(\d{4})-(reg|pre|post)-(\d+)"')
_GAMETIME = re.compile(r'data-gametime="([^"]+)"')
_POINTS = re.compile(r'score--points">\s*(\d+)\s*-\s*(\d+)\s*<')


def _kickoff(raw: str) -> str:
    try:
        dt = datetime.strptime(raw.strip(), "%m/%d/%Y %H:%M:%S %z")
    except ValueError:
        return ""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_schedule(page: str, now: datetime | None = None) -> list[Game]:
    """Regular-season games from one club's schedule page.

    Final games carry the score (the card shows the page's own club first); games not
    yet started carry the kickoff. A game past kickoff and not final is skipped, and so
    is a card whose time is still to be announced.
    """
    now = now or datetime.now(timezone.utc)
    cards = list(_CARD.finditer(page))
    out = []
    for i, m in enumerate(cards):
        away_nick, home_nick, season, kind, week = m.groups()
        if kind != "reg":
            continue
        away, home = canonical_team(away_nick), canonical_team(home_nick)
        if not away or not home:
            continue
        block = page[m.end(): cards[i + 1].start() if i + 1 < len(cards) else len(page)]
        gt = _GAMETIME.search(block)
        kickoff = _kickoff(gt.group(1)) if gt else ""
        if not kickoff:
            continue
        head = block[: block.find("matchup-cards__body")] if "matchup-cards__body" in block else block[:1500]
        g = Game(season=int(season), week=int(week), home=home, away=away, kickoff=kickoff, status=SCHEDULED)
        if "--post-game" in block[:400] and "FINAL" in head.upper():
            pts = _POINTS.search(head)
            if not pts:
                continue
            own, opp = int(pts.group(1)), int(pts.group(2))
            # Which club owns the page: the prefix says where the opponent plays ("AT" = club is away).
            at = re.search(r'(?:team-prefix|team-game-location)">\s*(?:<span>)?\s*(AT|VS)', block)
            if not at:
                continue
            club_away = at.group(1) == "AT"
            g.status = FINAL
            g.away_score, g.home_score = (own, opp) if club_away else (opp, own)
        elif "TBD" in _html.unescape(re.sub(r"<[^>]+>", " ", head)).upper():
            continue
        elif datetime.fromisoformat(kickoff.replace("Z", "+00:00")) <= now:
            continue                    # under way: the page's static HTML has no live score
        out.append(g)
    return out
