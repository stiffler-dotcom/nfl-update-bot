"""Run the full pipeline offline on built-in SAMPLE data.

Two fake "independent" sources mostly agree, but a few records are planted to
disagree so you can see the verification gate hold them back:
  * an injury whose status differs between sources (Questionable vs Doubtful)
  * an injury that only one source reports
  * a Week 13 stat line where the sources differ by 2 receiving yards
Player names are fictional. Scores and stats are randomly generated.
"""
from __future__ import annotations

import copy
import random
import shutil
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from .bot import Bot
from .config import Config
from .models import FINAL, IN_PROGRESS, SCHEDULED, Game, Injury, PlayerStats
from .storage import Store
from .teams import TEAMS

SEASON, CURRENT_WEEK = 2026, 14
DEMO_NOW = datetime(2026, 12, 13, 19, 45, tzinfo=timezone.utc)   # Sun Dec 13, 2:45 PM ET
WEEK1_SUNDAY_1PM = datetime(2026, 9, 13, 17, 0, tzinfo=timezone.utc)

BEARS = [("Jordan Hale", "QB"), ("Marcus Reed", "RB"), ("Chris Nolan", "RB"),
         ("Devin Cole", "WR"), ("Tyler Shaw", "WR"), ("Andre Banks", "TE")]


def _kick(week: int) -> str:
    # 1 PM ET; 17:00Z during EDT, 18:00Z after early November
    d = WEEK1_SUNDAY_1PM + timedelta(weeks=week - 1)
    if d.month >= 11 and not (d.month == 11 and d.day < 2):
        d += timedelta(hours=1)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


def _build_world():
    rng = random.Random(1920)  # deterministic sample data
    strength = {t: rng.uniform(-7, 7) for t in TEAMS}
    strength["CHI"] = 4.0
    games, stats = {}, {}
    for wk in range(1, 16):
        teams = list(TEAMS)
        rng.shuffle(teams)
        wk_games = []
        for i in range(0, 32, 2):
            home, away = teams[i], teams[i + 1]
            hs = max(0, round(rng.gauss(22 + strength[home] + 1.5, 8)))
            as_ = max(0, round(rng.gauss(22 + strength[away], 8)))
            if hs == as_:
                hs += 3
            if wk < CURRENT_WEEK:
                g = Game(SEASON, wk, home, away, _kick(wk), FINAL, hs, as_)
            elif wk == CURRENT_WEEK and "CHI" in (home, away):
                g = Game(SEASON, wk, home, away, _kick(wk), IN_PROGRESS, 17 if home == "CHI" else 10,
                         10 if home == "CHI" else 17, detail="Q3 6:21")
            else:
                g = Game(SEASON, wk, home, away, _kick(wk), SCHEDULED)
            wk_games.append(g)
        games[wk] = wk_games
        if wk < CURRENT_WEEK:
            rows = []
            for name, pos in BEARS:
                s = {f: 0 for f in ("pass_yds", "pass_td", "pass_int", "rush_yds", "rush_td",
                                    "rec", "rec_yds", "rec_td", "fum_lost")}
                if pos == "QB":
                    s.update(pass_yds=rng.randint(170, 330), pass_td=rng.randint(0, 3),
                             pass_int=rng.randint(0, 2), rush_yds=rng.randint(0, 45), rush_td=int(rng.random() < .15))
                elif pos == "RB":
                    big = name == "Marcus Reed"
                    s.update(rush_yds=rng.randint(40, 120) if big else rng.randint(10, 55),
                             rush_td=int(rng.random() < (.45 if big else .2)), rec=rng.randint(0, 5),
                             rec_yds=rng.randint(0, 40), fum_lost=int(rng.random() < .05))
                else:
                    s.update(rec=rng.randint(1, 9), rec_yds=rng.randint(10, 120),
                             rec_td=int(rng.random() < (.25 if pos == "WR" else .15)))
                rows.append(PlayerStats(SEASON, wk, name, "CHI", pos, s))
            stats[wk] = rows
    injuries = [
        Injury("Devin Cole", "CHI", "WR", "Out", "Hamstring"),
        Injury("Andre Banks", "CHI", "TE", "Questionable", "Ankle"),
        Injury("Chris Nolan", "CHI", "RB", "Questionable", "Knee"),
        Injury("Sam Ortiz", "CHI", "OT", "IR", "Shoulder"),
        Injury("Rival Player", "GB", "WR", "Out", "Foot"),   # filtered: not a followed team
    ]
    return games, stats, injuries


class FakeSource:
    def __init__(self, name, games, stats, injuries):
        self.name, self._g, self._s, self._i = name, games, stats, injuries

    def current_week(self):
        return SEASON, CURRENT_WEEK

    def games(self, season, week):
        return copy.deepcopy(self._g.get(week, []))

    def injuries(self):
        return copy.deepcopy(self._i)

    def player_stats(self, season, week, teams=None):
        return [p for p in copy.deepcopy(self._s.get(week, [])) if not teams or p.team in teams]


def make_sources():
    games, stats, injuries = _build_world()
    primary = FakeSource("Sample Source A", games, stats, injuries)

    # Second source: same facts, with planted disagreements.
    g2, s2, i2 = copy.deepcopy(games), copy.deepcopy(stats), copy.deepcopy(injuries)
    i2 = [replace(i, status="Doubtful") if i.player == "Chris Nolan" else i for i in i2]
    i2 = [i for i in i2 if i.player != "Sam Ortiz"]
    for p in s2[13]:
        if p.player == "Tyler Shaw":
            p.stats["rec_yds"] += 2
    secondary = FakeSource("Sample Source B", g2, s2, i2)
    return primary, secondary


def run_demo(cfg: Config) -> str:
    out = cfg.output_dir / "demo"
    db = cfg.data_dir / "demo.sqlite3"
    if db.exists():
        db.unlink()
    shutil.rmtree(out, ignore_errors=True)
    a, b = make_sources()
    demo_cfg = replace(cfg, output_dir=out)
    bot = Bot(demo_cfg, Store(db), games_src=a, games_check_src=b, injury_src=a, injury_check_src=b,
              stats_src=a, stats_check_src=b, week_src=[a])
    bot.weekly()                                    # verifies season results + stats, ranks weeks 1-13
    bot.refresh_games(SEASON, [CURRENT_WEEK, CURRENT_WEEK + 1])
    bot.refresh_injuries()
    page = bot.publish(SEASON, now=DEMO_NOW,
                       banner="SAMPLE DATA: fictional players and generated scores, shown as of "
                              "Sun Dec 13, 2:45 PM ET. Run `python -m nfl_bot daily` for live data.")
    return str(page)
