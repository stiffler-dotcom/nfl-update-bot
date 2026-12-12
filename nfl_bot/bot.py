"""Orchestration, scheduler and command line.

  python -m nfl_bot daily      fetch + verify games, scores, injuries; rebuild the update bar
  python -m nfl_bot scores     refresh games/scores only (for live polling)
  python -m nfl_bot weekly     verify the week's player stats and compute team + player rankings
  python -m nfl_bot run        keep running: daily 9:00 ET, weekly Tue, live scores every 5 min
  python -m nfl_bot status     show what is held back and why
  python -m nfl_bot demo       run the whole pipeline on built-in sample data (no network)
  python -m nfl_bot sync --query site=site.txt --query weeks=weeks.txt --out ops.json
                               build the website's database writes (see site_sync.py)
  python -m nfl_bot live --query site=week.txt --out ops.json
                               game-time refresh of the front page only (see live.py)
"""
from __future__ import annotations

import argparse
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import rankings, ticker
from .config import Config
from .models import FINAL, IN_PROGRESS, POSTPONED
from .storage import Store
from .teams import DIVISIONS, div_scope
from .verify import verify_games, verify_injuries, verify_stats

log = logging.getLogger("nfl_bot")
REGULAR_WEEKS = 18          # weeks 19-23 are the playoffs (see sources.espn)
ET = ZoneInfo("America/New_York")


# Source ranking: the clubs' own sites first, then ESPN (and betting lines), then the rest.
TIER_RANK = {"primary": 0, "secondary": 1, "tertiary": 2}


def tier_of(src) -> str:
    return getattr(src, "tier", "tertiary")


class Bot:
    """Wires independent sources to each kind of data, ranked primary > secondary > tertiary."""

    def __init__(self, cfg: Config, store: Store, *, games_src, games_check_src,
                 injury_src, injury_check_src, stats_src, stats_check_src, week_src,
                 extra_injury_srcs=(), extra_game_srcs=()):
        self.cfg, self.store = cfg, store
        self.pairs = {"games": (games_src, games_check_src, *extra_game_srcs),
                      "injuries": (injury_src, injury_check_src, *extra_injury_srcs),
                      "stats": (stats_src, stats_check_src)}
        self.week_src = week_src
        self.standings_src = None      # ESPN standings: playoff seeds and clinch marks
        self.pbp = None                # nflverse play-by-play, the second check on play yards

    @classmethod
    def live(cls, cfg: Config) -> "Bot":
        from .sources.espn import ESPNSource
        from .sources.sleeper import SleeperSource
        from .sources.sportsdb import SportsDBSource
        from .sources.official import OFFICIAL_SITES, OfficialSiteSource
        espn, sleeper = ESPNSource(), SleeperSource(cache_dir=cfg.data_dir)
        bot = cls(cfg, Store(cfg.db_path), games_src=espn, games_check_src=SportsDBSource(),
                  injury_src=espn, injury_check_src=sleeper,
                  stats_src=espn, stats_check_src=sleeper, week_src=[espn, sleeper])
        bot.standings_src = espn
        # nflverse play-by-play (the NFL's own stats feed): second check on play yardage.
        from .sources.nflverse import NflverseSource
        bot.pbp = NflverseSource(cache_dir=cfg.data_dir)
        # The official club sites are the primary source: schedule and final scores for
        # every game, and the injury designations of the covered teams.
        official = OfficialSiteSource(set(OFFICIAL_SITES), bot.current_week)
        bot.pairs["games"] = (official, *bot.pairs["games"])
        if any(t in OFFICIAL_SITES for t in cfg.covered):
            bot.pairs["injuries"] = (OfficialSiteSource(cfg.covered, bot.current_week), *bot.pairs["injuries"])
        return bot

    def source(self, kind: str, name: str):
        return next((s for s in self.pairs[kind] if s.name == name), None)

    def _primary(self, got) -> str | None:
        """Name of the primary-tier source among those that answered, if any."""
        names = {s.name: s for s in self.pairs.get("games", ()) + self.pairs.get("injuries", ()) + self.pairs.get("stats", ())}
        return next((n for n, _ in got if tier_of(names.get(n)) == "primary"), None)

    # ------------------------------------------------------------------ helpers
    def current_week(self) -> tuple[int, int]:
        for src in self.week_src:
            try:
                return src.current_week()
            except Exception as err:
                log.warning("%s current_week failed: %s", src.name, err)
        raise RuntimeError("could not determine the current NFL week from any source")

    def _fetch_both(self, kind, call):
        """Fetch from every source for `kind`. Needs at least two to answer."""
        got = []
        for src in sorted(self.pairs[kind], key=lambda s: TIER_RANK.get(tier_of(s), 2)):
            try:
                got.append((src.name, call(src)))
            except Exception as err:
                log.error("%s: %s failed (%s)", kind, src.name, err)
        if len(got) < 2:
            # Never publish on one source. Keep the last verified data and retry next run.
            log.error("%s: fewer than two sources answered; keeping last verified data", kind)
            return None
        return got

    def _report(self, label, results):
        ok = sum(r.ok for r in results)
        log.info("%s: %d verified, %d held", label, ok, len(results) - ok)
        for r in results:
            if not r.ok and self._mine(r.key):
                log.info("  HELD %s %s %s", r.key, r.status, r.diffs)

    def _mine(self, key: str) -> bool:
        return any(t in key for t in self.cfg.teams)

    # ------------------------------------------------------------------ jobs
    def refresh_games(self, season: int, weeks) -> None:
        results = []
        for wk in weeks:
            pair = self._fetch_both("games", lambda s: s.games(season, wk))
            if pair:
                results += verify_games(*pair, tol=self.cfg.kickoff_tolerance_min, primary=self._primary(pair))
        if results:
            self.store.save_results(results)
            self._report("games", results)

    def refresh_injuries(self) -> None:
        teams = self.cfg.covered
        pair = self._fetch_both("injuries", lambda s: [i for i in s.injuries() if i.team in teams])
        if pair:
            results = verify_injuries(*pair, primary=self._primary(pair))
            self.store.save_results(results, replace_injuries_for=teams)
            self._report("injuries", results)

    def refresh_player_stats(self, season: int, week: int) -> None:
        pair = self._fetch_both("stats", lambda s: s.player_stats(season, week, self.cfg.ranked))
        if pair:
            results = verify_stats(*pair)
            self.store.save_results(results)
            self._report(f"player stats wk {week}", results)

    def completed_week(self, season: int) -> int | None:
        """Latest week whose games are all verified final (or postponed), with none held."""
        games = self.store.games(season)
        held_weeks = {int(h["key"].split("-W")[1].split(":")[0])
                      for h in self.store.held() if h["kind"] == "game" and h["key"].startswith(f"{season}-W")}
        by_week: dict[int, list] = {}
        for g in games:
            if g["week"] <= REGULAR_WEEKS:      # playoff games are not ranked
                by_week.setdefault(g["week"], []).append(g)
        done = [w for w, gs in by_week.items() if w not in held_weeks
                and all(g["status"] in (FINAL, POSTPONED) for g in gs) and any(g["status"] == FINAL for g in gs)]
        return max(done) if done else None

    def rank(self, season: int, week: int) -> None:
        prev = {r["team"]: r["rank"] for r in self.store.team_rankings(season, week - 1)}
        rows = rankings.team_power_rankings(self.store.games(season), week, prev)
        self.store.save_team_rankings(season, week, rows)
        stats = self.store.player_stats(season, self.cfg.ranked, week)
        prev_p = {(r["scope"], r["player"], r["team"]): r["rank"]
                  for r in self.store.player_rankings(season, week - 1)}
        prows = []
        for team in sorted(self.cfg.ranked):   # each team's own rankings
            prows += rankings.player_rankings([s for s in stats if s["team"] == team], week, prev_p)
        # One combined list per ranked division (scope "DIV:<division>")
        div = []
        for name in self.cfg.rank_divisions:
            scope, members = div_scope(name), set(DIVISIONS[name])
            rows_d = [dict(r, scope=scope) for r in
                      rankings.player_rankings([s for s in stats if s["team"] in members], week)
                      if r["scope"] == "ALL"]
            for r in rows_d:
                r["prev_rank"] = prev_p.get((scope, r["player"], r["team"]))
            div += rows_d
        self.store.save_player_rankings(season, week, prows + div)
        for r in rows:
            if r["team"] in self.cfg.teams:
                log.info("Week %d power rank: %s #%d (prev %s)", week, r["team"], r["rank"], r["prev_rank"])

    def publish(self, season: int, now: datetime | None = None, banner: str = ""):
        page = ticker.write_outputs(self.store, self.cfg, season, now, banner)
        log.info("update bar written: %s", page)
        return page

    def daily(self):
        season, week = self.current_week()
        self.refresh_games(season, [week, week + 1])
        self.refresh_injuries()
        self.publish(season)

    def scores(self):
        season, week = self.current_week()
        self.refresh_games(season, [week])
        self.publish(season)

    def weekly(self, season: int | None = None, week: int | None = None):
        cur_season, cur_week = self.current_week()
        season = season or cur_season
        # Rankings need every team's results, so re-verify the whole season to date.
        self.refresh_games(season, range(1, min(week or cur_week, REGULAR_WEEKS) + 1))
        week = week or self.completed_week(season)
        if not week:
            log.warning("no completed, fully verified week yet; rankings skipped")
            return
        for wk in range(1, week + 1):  # backfill any missing earlier weeks once
            have = {r["scope"] for r in self.store.player_rankings(season, wk)}
            want = {div_scope(d) for d in self.cfg.rank_divisions}
            # Also when a division was added later, or the week predates kicker and
            # defense stats.
            if wk == week or not want <= have or not self.store.has_position(season, wk, "DST"):
                self.refresh_player_stats(season, wk)
                self.rank(season, wk)
        self.publish(season)

    def live_game_window(self, now: datetime) -> bool:
        season, _ = self.current_week()
        for g in self.store.games(season):
            if g["home"] in self.cfg.teams or g["away"] in self.cfg.teams:
                k = datetime.fromisoformat(g["kickoff"].replace("Z", "+00:00"))
                if g["status"] == IN_PROGRESS or (k - timedelta(minutes=10) <= now <= k + timedelta(hours=4.5)
                                                  and g["status"] != FINAL):
                    return True
        return False

    def run_forever(self):
        last_daily = last_weekly = last_report = None
        last_live = datetime.min.replace(tzinfo=timezone.utc)
        self._safe(self.daily)
        last_daily = datetime.now(ET).date()
        while True:
            now = datetime.now(timezone.utc)
            et = now.astimezone(ET)
            if et.hour >= self.cfg.daily_hour_et and last_daily != et.date():
                self._safe(self.daily)
                last_daily = et.date()
            iso_week = et.isocalendar()[:2]
            if et.weekday() == self.cfg.weekly_weekday and et.hour >= 10 and last_weekly != iso_week:
                self._safe(self.weekly)
                last_weekly = iso_week
            # Official injury reports: clubs post them by ~4 PM ET on practice days.
            if (et.weekday() in self.cfg.injury_report_weekdays and et.hour >= self.cfg.injury_report_hour_et
                    and last_report != et.date()):
                self._safe(self.daily)
                last_report = et.date()
            if (now - last_live >= timedelta(minutes=self.cfg.live_poll_minutes)
                    and self._safe(self.live_game_window, now)):
                self._safe(self.scores)
                last_live = now
            time.sleep(60)

    @staticmethod
    def _safe(fn, *a):
        try:
            return fn(*a)
        except Exception:
            log.exception("job %s failed; will retry on schedule", getattr(fn, "__name__", fn))
            return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="nfl_bot", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["daily", "scores", "weekly", "run", "status", "demo", "sync", "live"])
    ap.add_argument("--season", type=int)
    ap.add_argument("--week", type=int)
    ap.add_argument("--existing", help="sync: JSON of current site docs {path: {version, data}}")
    ap.add_argument("--query", action="append", metavar="COLLECTION=FILE",
                    help="sync: saved database query results, e.g. site=site.txt weeks=weeks.txt")
    ap.add_argument("--out", default="site_ops.json", help="sync: where to write the database writes")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    cfg = Config()

    if args.command == "demo":
        from .demo import run_demo
        print(run_demo(cfg))
        return 0

    bot = Bot.live(cfg)
    if args.command == "daily":
        bot.daily()
    elif args.command == "scores":
        bot.scores()
    elif args.command == "weekly":
        bot.weekly(args.season, args.week)
    elif args.command == "run":
        bot.run_forever()
    elif args.command == "sync":
        from .site_sync import run_sync
        ops = run_sync(bot, args.existing, args.out, args.query)
        print(f"{len(ops)} database write(s) -> {args.out}")
    elif args.command == "live":
        from .live import run_live
        ops = run_live(bot, args.out, args.query)
        print(f"{len(ops)} database write(s) -> {args.out}")
    elif args.command == "status":
        held = bot.store.held()
        print(f"{len(held)} item(s) held back:")
        for h in held:
            print(f"  [{h['kind']}] {h['key']}: {h['status']} {h['diffs']}")
    return 0
