import unittest
from datetime import datetime, timezone
from pathlib import Path
import tempfile

from nfl_bot import demo, rankings
from nfl_bot.bot import Bot
from nfl_bot.config import Config
from nfl_bot.models import FINAL, IN_PROGRESS, SCHEDULED, Game, Injury, PlayerStats, norm_name
from nfl_bot.sources import espn, sleeper, sportsdb
from nfl_bot.storage import Store
from nfl_bot.teams import canonical_team
from nfl_bot import ticker
from nfl_bot.verify import MISMATCH, SINGLE_SOURCE, VERIFIED, verify_games, verify_injuries, verify_stats


class Normalization(unittest.TestCase):
    def test_team_aliases(self):
        for raw in ("CHI", "chi", "Chicago Bears", "Bears"):
            self.assertEqual(canonical_team(raw), "CHI")
        self.assertEqual(canonical_team("WSH"), "WAS")
        self.assertEqual(canonical_team("Washington Commanders"), "WAS")
        self.assertIsNone(canonical_team("Chicago Cubs"))

    def test_names(self):
        self.assertEqual(norm_name("D'Andre Swift Jr."), norm_name("DAndre Swift"))
        self.assertEqual(norm_name("A.J. Brown"), "aj brown")


class Verification(unittest.TestCase):
    def g(self, **kw):
        base = dict(season=2026, week=14, home="CHI", away="GB", kickoff="2026-12-13T18:00:00Z",
                    status=IN_PROGRESS, home_score=14, away_score=7)
        base.update(kw)
        return Game(**base)

    def test_agreeing_score_is_verified(self):
        [r] = verify_games(("A", [self.g()]), ("B", [self.g(kickoff="2026-12-13T18:05:00Z")]))
        self.assertEqual(r.status, VERIFIED)
        self.assertEqual(r.sources, ("A", "B"))

    def test_score_disagreement_is_held(self):
        [r] = verify_games(("A", [self.g()]), ("B", [self.g(home_score=21)]))
        self.assertEqual(r.status, MISMATCH)
        self.assertIn("home_score", r.diffs)
        self.assertIsNone(r.record)

    def test_kickoff_outside_tolerance_is_held(self):
        [r] = verify_games(("A", [self.g()]), ("B", [self.g(kickoff="2026-12-13T21:25:00Z")]))
        self.assertEqual(r.status, MISMATCH)

    def test_one_source_only_is_held(self):
        res = verify_injuries(("A", [Injury("X Y", "CHI", "WR", "Out")]), ("B", []))
        self.assertEqual(res[0].status, SINGLE_SOURCE)

    def test_injury_fills_missing_detail_from_second_source(self):
        [r] = verify_injuries(("A", [Injury("X Y", "CHI", "", "Out")]),
                              ("B", [Injury("X. Y.", "CHI", "WR", "Out", "Knee")]))
        self.assertTrue(r.ok)
        self.assertEqual((r.record.position, r.record.detail), ("WR", "Knee"))

    def test_stats_must_match_exactly(self):
        a = PlayerStats(2026, 1, "X Y", "CHI", "WR", {"rec": 5, "rec_yds": 80})
        b = PlayerStats(2026, 1, "X Y", "CHI", "WR", {"rec": 5, "rec_yds": 80, "rec_td": 0})
        self.assertTrue(verify_stats(("A", [a]), ("B", [b]))[0].ok)
        b.stats["rec_yds"] = 81
        self.assertFalse(verify_stats(("A", [a]), ("B", [b]))[0].ok)


class ThreeSources(unittest.TestCase):
    def inj(self, status, detail=""):
        return [Injury("X Y", "CHI", "WR", status, detail)]

    def test_any_two_of_three_confirm(self):
        [r] = verify_injuries(("Official", self.inj("Out", "Knee; practice: Wed DNP")),
                              ("ESPN", self.inj("Out")), ("Sleeper", self.inj("Questionable")))
        self.assertTrue(r.ok)
        self.assertEqual(r.sources, ("Official", "ESPN"))
        self.assertEqual(r.record.status, "Out")
        self.assertIn("practice", r.record.detail)

    def test_three_way_disagreement_is_held(self):
        [r] = verify_injuries(("A", self.inj("Out")), ("B", self.inj("Doubtful")), ("C", self.inj("Questionable")))
        self.assertEqual(r.status, MISMATCH)
        self.assertEqual(set(r.diffs["status"]), {"A", "B", "C"})

    def test_one_of_three_is_not_enough(self):
        [r] = verify_injuries(("A", self.inj("Out")), ("B", []), ("C", []))
        self.assertEqual(r.status, SINGLE_SOURCE)


class Parsers(unittest.TestCase):
    def test_official_injury_report(self):
        from nfl_bot.sources.official import parse_injury_report
        page = ('<span class="nfl-o-injury-report__club-name">Chicago Bears</span></div><div>'
                "<table><thead><tr><th>Player</th><th>Position</th><th>Injury</th><th>Wed</th><th>Thu</th>"
                "<th>Fri</th><th>Game Status</th></tr></thead><tbody>"
                "<tr><td><a>X Y</a></td><td>TE</td><td>Knee</td><td>DNP</td><td>DNP</td><td>DNP</td><td>OUT</td></tr>"
                "<tr><td>Z W</td><td>OL</td><td>Elbow</td><td>FP</td><td>FP</td><td>FP</td><td>(-)</td></tr>"
                "</tbody></table>")
        [i] = parse_injury_report(page)
        self.assertEqual((i.player, i.team, i.status), ("X Y", "CHI", "Out"))
        self.assertEqual(i.detail, "Knee; practice: Wed DNP Thu DNP Fri DNP")

    """Payloads mirror the shape of each public API's responses."""

    def test_espn_scoreboard(self):
        data = {"events": [{"id": "401", "date": "2026-12-13T18:00Z", "week": {"number": 14},
                            "status": {"type": {"state": "in", "name": "STATUS_IN_PROGRESS", "shortDetail": "Q2 3:10"}},
                            "competitions": [{"competitors": [
                                {"homeAway": "home", "score": "10", "team": {"abbreviation": "CHI"}},
                                {"homeAway": "away", "score": "3", "team": {"abbreviation": "GB"}}]}]}]}
        [g] = espn.parse_scoreboard(data, 2026, 14)
        self.assertEqual((g.home, g.away, g.status, g.home_score, g.away_score), ("CHI", "GB", IN_PROGRESS, 10, 3))
        self.assertEqual(g.kickoff, "2026-12-13T18:00:00Z")

    def test_espn_injuries(self):
        data = {"injuries": [{"displayName": "Chicago Bears", "injuries": [
            {"status": "Injured Reserve", "athlete": {"displayName": "X Y", "position": {"abbreviation": "OT"}},
             "details": {"type": "Knee"}},
            {"status": "Day-To-Day", "athlete": {"displayName": "Z W"}}]}]}
        [i] = espn.parse_injuries(data)
        self.assertEqual((i.team, i.status, i.detail), ("CHI", "IR", "Knee"))

    def test_espn_boxscore(self):
        summary = {"boxscore": {"players": [{"team": {"abbreviation": "CHI"}, "statistics": [
            {"name": "receiving", "keys": ["receptions", "receivingYards", "yardsPerReception", "receivingTouchdowns"],
             "athletes": [{"athlete": {"displayName": "X Y"}, "stats": ["6", "102", "17", "1"]}]},
            {"name": "fumbles", "keys": ["fumbles", "fumblesLost"],
             "athletes": [{"athlete": {"displayName": "X Y"}, "stats": ["1", "1"]}]}]}]}}
        [p] = espn.parse_boxscore(summary, 2026, 14)
        self.assertEqual(p.stats, {"rec": 6, "rec_yds": 102, "rec_td": 1, "fum_lost": 1})

    def test_sportsdb_events(self):
        data = {"events": [
            {"strHomeTeam": "Chicago Bears", "strAwayTeam": "Green Bay Packers", "intHomeScore": "24",
             "intAwayScore": "20", "strStatus": "FT", "strTimestamp": "2026-12-13T18:00:00", "intRound": "14"},
            {"strHomeTeam": "Detroit Lions", "strAwayTeam": "Chicago Bears", "intHomeScore": None,
             "intAwayScore": None, "strStatus": "NS", "dateEvent": "2026-12-20", "strTime": "18:00:00"}]}
        a, b = sportsdb.parse_events(data, 2026, 14)
        self.assertEqual((a.status, a.home_score, a.away, a.kickoff), (FINAL, 24, "GB", "2026-12-13T18:00:00Z"))
        self.assertEqual((b.status, b.home_score, b.kickoff), (SCHEDULED, None, "2026-12-20T18:00:00Z"))

    def test_sleeper(self):
        players = {"1": {"full_name": "X Y", "team": "CHI", "position": "WR", "injury_status": "Out",
                         "injury_body_part": "Hamstring"},
                   "2": {"full_name": "Z W", "team": "CHI", "position": "LB", "injury_status": None}}
        [i] = sleeper.parse_injuries(players)
        self.assertEqual((i.player, i.status, i.detail), ("X Y", "Out", "Hamstring"))
        [p] = sleeper.parse_stats({"1": {"rec": 4.0, "rec_yd": 55.0}, "2": {"tkl": 9}}, players, 2026, 3)
        self.assertEqual((p.stats["rec"], p.stats["rec_yds"], p.stats["rec_td"]), (4, 55, 0))


class Rankings(unittest.TestCase):
    def test_fantasy_points(self):
        self.assertEqual(rankings.fantasy_points({"pass_yds": 250, "pass_td": 2, "pass_int": 1}), 16.0)
        self.assertEqual(rankings.fantasy_points({"rec": 5, "rec_yds": 70, "rec_td": 1}), 15.5)

    def test_unbeaten_team_ranks_first(self):
        games = [dict(week=1, kickoff="a", status=FINAL, home="CHI", away="GB", home_score=30, away_score=10),
                 dict(week=2, kickoff="b", status=FINAL, home="DET", away="CHI", home_score=7, away_score=21)]
        rows = rankings.team_power_rankings(games, 2)
        self.assertEqual(rows[0]["team"], "CHI")
        self.assertEqual(len(rows), 32)


class EndToEnd(unittest.TestCase):
    def test_demo_only_publishes_verified_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(teams={"CHI"}, data_dir=Path(tmp), output_dir=Path(tmp) / "out")
            page = demo.run_demo(cfg)
            self.assertTrue(Path(page).exists())
            store = Store(Path(tmp) / "demo.sqlite3")
            everything = ticker.build_items(store, cfg, 2026, demo.DEMO_NOW)
            feeds = ticker.team_feeds(everything, cfg.covered)
            self.assertEqual(len(feeds), 32)                   # one feed per team
            gb = " | ".join(i["text"] for i in feeds["GB"])
            self.assertIn("Rival Player", gb)                 # other teams are covered too ...
            items = feeds["CHI"]
            self.assertTrue(all("CHI" in i["teams"] for i in items))
            text = " | ".join(i["text"] for i in items)
            self.assertIn("LIVE CHI", text)
            self.assertIn("WILL MISS Week 14", text)          # Out player misses the live game
            self.assertIn("Devin Cole", text)
            self.assertNotIn("Chris Nolan", text)             # sources disagree -> held
            self.assertNotIn("Sam Ortiz", text)               # one source only -> held
            self.assertNotIn("Rival Player", text)            # ... but stay out of the Bears feed
            self.assertTrue(all(len(i["verified_by"]) == 2 for i in items if i["type"] != "ranking"))
            names = {r["player"] for r in store.player_rankings(2026, 13)}
            self.assertNotIn("Tyler Shaw", names)             # stat line held -> not ranked

    def test_source_outage_keeps_last_verified_data(self):
        a, b = demo.make_sources()

        class Down:
            name = "Down"
            def injuries(self):
                raise RuntimeError("timeout")

        with tempfile.TemporaryDirectory() as tmp:
            store = Store(":memory:")
            cfg = Config(teams={"CHI"}, data_dir=Path(tmp), output_dir=Path(tmp))
            bot = Bot(cfg, store, games_src=a, games_check_src=b, injury_src=a, injury_check_src=b,
                      stats_src=a, stats_check_src=b, week_src=[a])
            bot.refresh_injuries()
            before = store.injuries({"CHI"})
            bot.pairs["injuries"] = (a, Down())
            bot.refresh_injuries()
            self.assertEqual(store.injuries({"CHI"}), before)
            self.assertTrue(before)


class Divisions(unittest.TestCase):
    def test_each_ranked_division_gets_its_own_player_list(self):
        def line(name, team, yds):
            return PlayerStats(2026, 1, name, team, "WR", {"rec": 5, "rec_yds": yds})
        stats = [line("Bear One", "CHI", 90), line("Lion One", "DET", 80),
                 line("Cowboy One", "DAL", 120), line("Eagle One", "PHI", 60),
                 line("Saint One", "NO", 200)]

        class Src:
            def __init__(self, n): self.name = n
            def player_stats(self, season, week, teams=None):
                return [s for s in stats if not teams or s.team in teams]

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(teams={"CHI"}, rank_divisions=["NFC North", "NFC East"], rank_teams=set(),
                         data_dir=Path(tmp), output_dir=Path(tmp))
            self.assertIn("DAL", cfg.ranked)
            self.assertNotIn("NO", cfg.ranked)
            store = Store(":memory:")
            a, b = Src("A"), Src("B")
            bot = Bot(cfg, store, games_src=a, games_check_src=b, injury_src=a, injury_check_src=b,
                      stats_src=a, stats_check_src=b, week_src=[a])
            bot.refresh_player_stats(2026, 1)
            bot.rank(2026, 1)
            east = store.player_rankings(2026, 1, "DIV:NFC East")
            north = store.player_rankings(2026, 1, "DIV:NFC North")
            self.assertEqual([r["player"] for r in east], ["Cowboy One", "Eagle One"])
            self.assertEqual([r["player"] for r in north], ["Bear One", "Lion One"])
            self.assertFalse(any(r["team"] == "NO" for r in store.player_rankings(2026, 1)))




class SiteSync(unittest.TestCase):
    def make_bot(self, tmp):
        a, b = demo.make_sources()
        cfg = Config(teams={"CHI"}, data_dir=Path(tmp), output_dir=Path(tmp) / "out")
        return Bot(cfg, Store(":memory:"), games_src=a, games_check_src=b, injury_src=a,
                   injury_check_src=b, stats_src=a, stats_check_src=b, week_src=[a])

    def test_points_lock_and_week_resets(self):
        from nfl_bot import site_sync
        with tempfile.TemporaryDirectory() as tmp:
            bot = self.make_bot(tmp)
            docs = site_sync.build_docs(bot, {}, demo.DEMO_NOW)
            w13 = docs["weeks/w13"]
            self.assertEqual(w13["status"], "final")               # all week-13 games final + verified
            self.assertNotIn("CHI:tyler shaw", w13["points"])     # held stat line earns nothing
            self.assertEqual(docs["site/state"]["week"], 14)       # counter moved to the next week
            self.assertEqual(docs["weeks/w14"]["status"], "live")

            # A finished week is never rewritten, and written points never change.
            existing = {"weeks/w13": {"version": 3, "data": w13},
                        "weeks/w14": {"version": 2, "data": dict(docs["weeks/w14"], points={"CHI:jordan hale": 99.0})}}
            docs2 = site_sync.build_docs(self.make_bot(tmp), existing, demo.DEMO_NOW)
            self.assertNotIn("weeks/w13", docs2)
            self.assertEqual(docs2["weeks/w14"]["points"]["CHI:jordan hale"], 99.0)
            ops = site_sync.to_ops(docs2, existing)
            self.assertNotIn("weeks/w14", [o["path"] for o in ops])   # unchanged: no write
            existing["weeks/w14"]["data"] = dict(existing["weeks/w14"]["data"], gamesFinal=-1)
            ops = site_sync.to_ops(docs2, existing)
            self.assertEqual([o.get("ifVersion") for o in ops if o["path"] == "weeks/w14"], [2])

    def test_fantasy_pool(self):
        from nfl_bot import site_sync
        with tempfile.TemporaryDirectory() as tmp:
            docs = site_sync.build_docs(self.make_bot(tmp), {}, demo.DEMO_NOW)
            meta = docs["site/fp-meta"]
            self.assertEqual(meta["next"], 14)
            self.assertEqual(meta["through"], 13)
            for t, fs in meta["def"].items():
                self.assertTrue(all(0.8 <= f <= 1.2 for f in fs.values()), t)
            rows = docs["site/fp-WR"]["players"] + docs["site/fp-RB"]["players"]
            self.assertTrue(rows)
            for name, team, status, weeks in rows:
                self.assertEqual(len(weeks), 13)
                if name == "Tyler Shaw":
                    self.assertIsNone(weeks[12])             # held (unverified) week-13 line not used
            # A catch is stored with its count so the page can rescore to PPR/standard.
            self.assertTrue(any(isinstance(w, list) for _, _, _, ws in rows for w in ws))

    def test_key_matches_site(self):
        from nfl_bot.site_sync import player_key
        self.assertEqual(player_key("JAX", "Kyle Pitts Sr."), "JAX:kyle pitts")
        self.assertEqual(player_key("CHI", "D'Andre Swift"), "CHI:dandre swift")


class KickersAndDefenses(unittest.TestCase):
    SUMMARY = {
        "boxscore": {
            "teams": [
                {"team": {"abbreviation": "KC"}, "statistics": [
                    {"name": "totalYards", "displayValue": "399"}, {"name": "interceptions", "displayValue": "2"},
                    {"name": "sacksYardsLost", "displayValue": "0-0"}, {"name": "fumblesLost", "displayValue": "1"}]},
                {"team": {"abbreviation": "LAR"}, "statistics": [
                    {"name": "totalYards", "displayValue": "238"}, {"name": "interceptions", "displayValue": "0"},
                    {"name": "sacksYardsLost", "displayValue": "3-24"}, {"name": "fumblesLost", "displayValue": "0"}]}],
            "players": [
                {"team": {"abbreviation": "KC"}, "statistics": [{"name": "kicking", "keys": [
                    "fieldGoalsMade/fieldGoalAttempts", "fieldGoalPct", "longFieldGoalMade",
                    "extraPointsMade/extraPointAttempts", "totalKickingPoints"],
                    "athletes": [{"athlete": {"displayName": "Justin Tucker"}, "stats": ["3/4", "75.0", "52", "1/2", "13"]}]}]}]},
        "scoringPlays": [
            {"type": {"abbreviation": "FG"}, "team": {"abbreviation": "KC"}, "text": "Justin Tucker 52 Yd Field Goal"},
            {"type": {"abbreviation": "FG"}, "team": {"abbreviation": "KC"}, "text": "Justin Tucker 44 Yd Field Goal"},
            {"type": {"abbreviation": "FG"}, "team": {"abbreviation": "KC"}, "text": "Justin Tucker 21 Yd Field Goal"},
            {"type": {"abbreviation": "TD"}, "team": {"abbreviation": "LAR"}, "text": "Kam Kinchens 40 Yd Interception Return (Kick)"},
            {"type": {"abbreviation": "TD"}, "team": {"abbreviation": "KC"}, "text": "Kenneth Walker III 5 Yd Rush (Kick)"},
            {"type": {"abbreviation": "SF"}, "team": {"abbreviation": "KC"}, "text": "Chris Jones Safety"}],
    }

    def test_espn_kicker_and_defense_lines(self):
        from nfl_bot.sources.espn import parse_boxscore
        rows = {p.player: p for p in parse_boxscore(self.SUMMARY, 2026, 13)}
        self.assertEqual(rows["Justin Tucker"].stats, {"fg_0_39": 1, "fg_40_49": 1, "fg_50": 1, "fg_miss": 1,
                                                        "xp": 1, "xp_miss": 1})
        self.assertEqual(rows["Chiefs D/ST"].stats, {"sack": 3, "def_int": 0, "fum_rec": 0, "def_td": 0,
                                                      "safety": 1, "yds_allow": 238})
        # Rams: 2 interceptions and a fumble recovery off KC, one pick-six, no offensive TDs counted.
        self.assertEqual(rows["Rams D/ST"].stats, {"sack": 0, "def_int": 2, "fum_rec": 1, "def_td": 1,
                                                    "safety": 0, "yds_allow": 399})

    def test_sleeper_lines_match(self):
        from nfl_bot.sources.espn import parse_boxscore
        from nfl_bot.sources.sleeper import parse_stats
        from nfl_bot.verify import verify_stats
        players = {"k1": {"position": "K", "team": "KC", "full_name": "Justin Tucker"},
                   "LAR": {"position": "DEF", "team": "LAR"}}
        stats = {"k1": {"fga": 4, "fgm": 3, "fgm_20_29": 1, "fgm_40_49": 1, "fgm_50p": 1, "xpa": 2, "xpm": 1},
                 "LAR": {"int": 2, "fum_rec": 1, "def_td": 1, "yds_allow": 399}}
        sl = parse_stats(stats, players, 2026, 13)
        es = [p for p in parse_boxscore(self.SUMMARY, 2026, 13) if p.player in ("Justin Tucker", "Rams D/ST")]
        res = verify_stats(("ESPN", es), ("Sleeper", sl))
        self.assertEqual([r.status for r in res], ["verified", "verified"])

    def test_scoring(self):
        from nfl_bot.rankings import fantasy_points
        self.assertEqual(fantasy_points({"fg_0_39": 1, "fg_40_49": 1, "fg_50": 1, "fg_miss": 1, "xp": 1,
                                         "xp_miss": 1}, "K"), 11)
        # 2 INT, 1 FR, 1 TD = 4+2+6; 399 yards = -1; 17 points allowed = +1.
        self.assertEqual(fantasy_points({"def_int": 2, "fum_rec": 1, "def_td": 1, "yds_allow": 399}, "DST", 17), 12)
        self.assertEqual(fantasy_points({"yds_allow": 90}, "DST", 0), 10)


class SyncInputs(unittest.TestCase):
    def test_query_files_and_unchanged_docs(self):
        from nfl_bot import site_sync
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "weeks.txt"
            f.write_text('{"notice":"x","data":{"week":14,"status":"live","points":{},"updatedAt":"a"},"id":"w14","version":3}\n')
            ex = site_sync.load_query_files([f"weeks={f}"])
            self.assertEqual(ex["weeks/w14"]["version"], 3)
            same = {"weeks/w14": {"week": 14, "status": "live", "points": {}, "updatedAt": "b"}}
            self.assertEqual(site_sync.to_ops(same, ex), [])
            changed = {"weeks/w14": {"week": 14, "status": "live", "points": {"CHI:x y": 5.0}, "updatedAt": "b"}}
            self.assertEqual(site_sync.to_ops(changed, ex)[0]["ifVersion"], 3)


class TickerMix(unittest.TestCase):
    def test_types_alternate(self):
        items = ([{"type": "missing", "text": f"m{i}"} for i in range(3)]
                 + [{"type": "injury", "text": f"q{i}"} for i in range(2)]
                 + [{"type": "ranking", "text": "r0"}, {"type": "score", "text": "s0"}])
        self.assertEqual([i["type"] for i in ticker.mix(items)],
                         ["score", "missing", "injury", "ranking", "missing", "injury", "missing"])


class Playoffs(unittest.TestCase):
    @staticmethod
    def g(week, home, away, hs, as_, status=FINAL):
        return {"week": week, "home": home, "away": away, "home_score": hs, "away_score": as_,
                "status": status, "kickoff": f"2027-01-{week - 9:02d}T21:30:00Z"}

    def test_reseeding(self):
        from nfl_bot import playoffs
        afc = ["DEN", "NE", "JAX", "PIT", "HOU", "BUF", "LAC"]
        games = [self.g(19, "NE", "LAC", 16, 3), self.g(19, "JAX", "BUF", 24, 27), self.g(19, "PIT", "HOU", 6, 30)]
        b = playoffs.bracket(games, {"AFC": afc, "NFC": [None] * 7})["AFC"]
        self.assertEqual([m["w"] for m in b["wc"]], ["NE", "BUF", "HOU"])
        # #1 DEN hosts the lowest seed left (#6 BUF); #2 NE hosts #5 HOU.
        self.assertEqual([(m["h"], m["a"]) for m in b["div"]], [("DEN", "BUF"), ("NE", "HOU")])
        self.assertIsNone(b["conf"]["h"])

    def test_clinch_marks(self):
        from nfl_bot import playoffs
        R = playoffs.Records([])
        def setrec(t, w, l):
            R.r[t].update(w=w, l=l)
            R.r[t]["res"] = [("X", 1.0)] * w + [("X", 0.0)] * l
        for t in [t for d, ts in playoffs.DIVISIONS.items() if d.startswith("AFC") for t in ts]:
            setrec(t, 5, 10)                       # 15 played, 2 left: at most 7 wins
        setrec("BUF", 14, 1)                       # nobody else can reach 14 wins
        setrec("KC", 9, 6)                         # 9 wins: no AFC West rival can catch up
        setrec("TEN", 1, 14)
        for t in ("HOU", "IND", "JAX"):
            setrec(t, 10, 5)                       # three AFC South teams above TEN's best
        marks = playoffs.clinch(R, "AFC")
        self.assertEqual(marks["BUF"], "1")
        self.assertEqual(marks["KC"], "y")
        self.assertEqual(marks["TEN"], "e")
        self.assertEqual(marks["MIA"], "")
        self.assertEqual(playoffs.confirmed("y", "x"), "x")      # only what both confirm
        self.assertEqual(playoffs.confirmed("", "e"), "")

    def test_head_to_head_breaks_division_tie(self):
        from nfl_bot import playoffs
        games = [self.g(1, "CHI", "GB", 20, 10), self.g(2, "GB", "SF", 30, 3), self.g(3, "SF", "CHI", 30, 3)]
        R = playoffs.Records(games)
        self.assertEqual(R.rec("CHI"), R.rec("GB"))
        self.assertEqual(playoffs.division_order(R, "NFC North")[0], "CHI")

    def test_doc_pending_seed_and_bracket_lock(self):
        from nfl_bot import playoffs
        store = Store(":memory:")
        standings = {t: {"w": 0, "l": 0, "t": 0, "seed": None, "clincher": ""}
                     for ts in playoffs.DIVISIONS.values() for t in ts}
        R = playoffs.Records([])
        for conf in playoffs.CONFS:
            for i, t in enumerate(playoffs.seed_order(R, conf)):
                standings[t]["seed"] = i + 1
        a, b = [t for t, v in standings.items() if playoffs.conference(t) == "AFC" and v["seed"] in (6, 7)]
        standings[a]["seed"], standings[b]["seed"] = standings[b]["seed"], standings[a]["seed"]
        docs = playoffs.build_doc(store, 2026, standings, "2026-12-09T00:00:00Z")
        seeds = docs["site/playoffs"]["conf"]["AFC"]["seeds"]
        self.assertEqual([x.get("p") for x in seeds[5:]], [1, 1])
        self.assertEqual(set(seeds[5]["alt"]), {a, b})
        self.assertFalse(docs["site/playoffs"]["final"])
        self.assertNotIn("site/brk-lock", docs)
        self.assertEqual(playoffs.build_doc(store, 2026, None, "x"), {})

    def test_postseason_weeks(self):
        src = espn.ESPNSource(fetch=lambda url: {"season": {"year": 2026, "type": 3}, "week": {"number": 2}})
        self.assertEqual(src.current_week(), (2026, 20))
        seen = []
        db = sportsdb.SportsDBSource(fetch=lambda url: seen.append(url) or {"events": []})
        db.games(2026, 19)
        self.assertIn("r=160", seen[0])
        self.assertEqual(db.games(2026, 22), [])

    def test_bracket_has_picks(self):
        from nfl_bot import playoffs
        pk = {"AFC": {"wc": ["NE", None, None], "div": [], "conf": None},
              "NFC": {"wc": [None, None, None], "div": [], "conf": None}, "sb": None}
        empty = {"AFC": {"wc": [None] * 3, "div": [], "conf": None}, "NFC": {"wc": [None] * 3, "div": [], "conf": None}, "sb": None}
        self.assertTrue(playoffs._has_picks(pk))
        self.assertFalse(playoffs._has_picks(empty))

    def test_playoff_odds(self):
        from nfl_bot import playoffs
        teams = [t for ts in playoffs.DIVISIONS.values() for t in ts]
        # Week 1 played (the first team of each pair won big); week 2 still to play.
        done = [self.g(1, teams[i], teams[i + 1], 35, 3) for i in range(0, 32, 2)]
        left = [self.g(2, teams[i + 1], teams[i], None, None, SCHEDULED) for i in range(0, 32, 2)]
        o = playoffs.odds(done + left, sims=300, seed=7)
        self.assertEqual(o, playoffs.odds(done + left, sims=300, seed=7))      # steady between runs
        self.assertTrue(all(0 < v < 100 for v in o.values()))                 # nothing settled after 2 weeks
        for conf in playoffs.CONFS:                                          # 7 spots per conference
            self.assertAlmostEqual(sum(v for t, v in o.items() if playoffs.conference(t) == conf), 700, delta=3)
        self.assertGreater(o[teams[0]], o[teams[1]])                          # the 35-3 winner is ahead
        # Season over: every number is settled.
        final = playoffs.odds(done, sims=10)
        self.assertEqual(sorted(set(final.values())), [0, 100])
        self.assertEqual(sum(final.values()), 1400)

    def test_previous_week_seeds_kept(self):
        from nfl_bot import playoffs
        store = Store(":memory:")
        standings = {t: {"w": 0, "l": 0, "t": 0, "seed": None, "clincher": ""}
                     for ts in playoffs.DIVISIONS.values() for t in ts}
        R = playoffs.Records([])
        for conf in playoffs.CONFS:
            for i, t in enumerate(playoffs.seed_order(R, conf)):
                standings[t]["seed"] = i + 1
        old = {"season": 2026, "through": -1, "conf": {"AFC": {"seeds": [{"t": "BUF"}]}, "NFC": {"seeds": []}}}
        doc = playoffs.build_doc(store, 2026, standings, "x", {"site/playoffs": {"data": old}})["site/playoffs"]
        self.assertEqual(doc["prev"], {"through": -1, "AFC": ["BUF"], "NFC": []})
        again = playoffs.build_doc(store, 2026, standings, "y", {"site/playoffs": {"data": doc}})["site/playoffs"]
        self.assertEqual(again["prev"], doc["prev"])      # same week: the comparison stays


class FrontPage(unittest.TestCase):
    """site/week: schedule, live score, latest play."""

    def _board(self, state="in", name="STATUS_IN_PROGRESS", sit=True):
        comp = {"competitors": [
            {"homeAway": "home", "score": "17", "team": {"id": "4", "abbreviation": "CIN"}},
            {"homeAway": "away", "score": "14", "team": {"id": "12", "abbreviation": "KC"}}],
            "broadcasts": [{"names": ["Fox"]}]}
        if sit:
            comp["situation"] = {"possession": "12", "downDistanceText": "3rd & 4 at CIN 32", "isRedZone": False,
                                 "lastPlay": {"text": "P.Mahomes pass short right to T.Kelce for 9 yards"}}
        return {"events": [{"id": "1", "date": "2026-12-13T18:00Z", "competitions": [comp],
                            "status": {"period": 3, "displayClock": "4:12", "type": {"state": state, "name": name}}}]}

    def test_live_fields(self):
        from nfl_bot import live
        g = live.parse_live(self._board())[("KC", "CIN")]
        self.assertEqual((g["st"], g["q"], g["as"], g["hs"], g["pos"], g["tv"]), ("in", "Q3 4:12", 14, 17, "KC", "Fox"))
        self.assertIn("T.Kelce", g["last"])
        self.assertEqual(live.parse_live(self._board(name="STATUS_HALFTIME"))[("KC", "CIN")]["q"], "Halftime")
        pre = live.parse_live(self._board(state="pre", name="STATUS_SCHEDULED", sit=False))[("KC", "CIN")]
        self.assertEqual((pre["q"], pre["pos"], pre["last"]), ("", None, ""))

    def test_time_left(self):
        from nfl_bot import live
        g = live.parse_live(self._board())[("KC", "CIN")]          # Q3 4:12
        self.assertEqual(g["rem"], 900 + 252)
        self.assertEqual(live._remaining({"period": 2, "clock": 0.0}), 1800)   # halftime
        self.assertEqual(live._remaining({"period": 5, "clock": 400.0}), 0)    # overtime

    def test_summary_plays(self):
        from nfl_bot import live
        s = {"drives": {"current": {"plays": [{"text": "J.Burrow sacked at CIN 20 for -6 yards"}]}},
             "scoringPlays": [{"team": {"abbreviation": "KC"}, "text": "Harrison Butker 44 Yd Field Goal"}]}
        self.assertEqual(live.last_play_from_summary(s, False), ("J.Burrow sacked at CIN 20 for -6 yards", "play"))
        self.assertEqual(live.last_play_from_summary(s, True), ("KC: Harrison Butker 44 Yd Field Goal", "score"))

    def test_week_doc_scores_and_checks(self):
        from nfl_bot import live
        a, b = demo.make_sources()
        bot = Bot(Config(teams={"CHI"}), Store(":memory:"), games_src=a, games_check_src=b, injury_src=a,
                  injury_check_src=b, stats_src=a, stats_check_src=b, week_src=[a])
        espn_g = Game(2026, 14, "CIN", "KC", "2026-12-13T18:00:00Z", IN_PROGRESS, 17, 14, source_id="1")

        class Src:
            def __init__(self, name, games): self.name, self._g = name, games
            def games(self, season, week): return self._g
        agree = Game(2026, 14, "CIN", "KC", "2026-12-13T18:00:00Z", IN_PROGRESS, 17, 14)
        lagging = Game(2026, 14, "CIN", "KC", "2026-12-13T18:00:00Z", IN_PROGRESS, 10, 14)
        for check, want in ((agree, 1), (lagging, 0)):
            bot.pairs["games"] = (Src("ESPN", [espn_g]), Src("TheSportsDB", [check]))
            doc = live.build_week_doc(bot, 2026, 14, "now", fetch=lambda url: self._board())
            g = doc["games"][0]
            self.assertEqual((g["a"], g["h"], g["as"], g["hs"], g["v"]), ("KC", "CIN", 14, 17, want))
            self.assertEqual(g["kv"], 0)          # nothing verified in the store yet
        # One source down: nothing is written.
        bot.pairs["games"] = (Src("ESPN", [espn_g]),)
        self.assertIsNone(live.build_week_doc(bot, 2026, 14, "now", fetch=lambda url: self._board()))


class QuarterScores(unittest.TestCase):
    def test_line_scores(self):
        from nfl_bot.live import _linescores, quarter_scores
        side = lambda *v: {"linescores": [{"value": float(x), "period": i + 1} for i, x in enumerate(v)]}
        ls = _linescores({"away": side(6, 3, 0, 0), "home": side(0, 10, 7, 10)})
        self.assertEqual(ls, [[6, 3, 0, 0], [0, 10, 7, 10]])
        self.assertEqual(quarter_scores(ls, 9, 27), ls)
        self.assertIsNone(quarter_scores(ls, 9, 24))          # doesn't add up to the verified final
        self.assertIsNone(_linescores({"away": side(6, 3), "home": side(0, 10)}))


class ScoringPlays(unittest.TestCase):
    def summary(self, final_play_score=(7, 3)):
        team = lambda ab: {"abbreviation": ab}
        play = lambda t, per, clk, a, h, text, **kw: dict({"type": {"text": t}, "period": {"number": per},
                     "clock": {"displayValue": clk}, "awayScore": a, "homeScore": h, "text": text}, **kw)
        return {
            "header": {"competitions": [{"competitors": [{"id": "1", "team": {"abbreviation": "MIN"}},
                                                          {"id": "2", "team": {"abbreviation": "NE"}}]}]},
            "scoringPlays": [
                {"type": {"abbreviation": "FG"}, "text": "Andy Borregales 47 Yd Field Goal", "period": {"number": 2},
                 "clock": {"displayValue": "2:41"}, "team": team("NE"), "awayScore": 0, "homeScore": 3},
                {"type": {"abbreviation": "TD"}, "text": "Jordan Mason 3 Yd Rush (Will Reichard Kick)", "period": {"number": 3},
                 "clock": {"displayValue": "6:09"}, "team": team("MIN"), "awayScore": final_play_score[0], "homeScore": final_play_score[1]}],
            "drives": {"previous": [
                {"team": team("NE"), "result": "FG", "plays": [
                    play("Rush", 2, "3:10", 0, 0, "run", start={"yardsToEndzone": 30}),
                    play("Field Goal Good", 2, "2:41", 0, 3, "A.Borregales 47 yard field goal is GOOD.", start={"yardsToEndzone": 29})]},
                {"team": team("MIN"), "result": "DOWNS", "plays": [
                    play("Pass Incompletion", 3, "9:24", 0, 3, "(Shotgun) K.Cousins pass incomplete short left to A.Jones.",
                         start={"yardsToEndzone": 13}, end={"yardsToEndzone": 13, "team": {"id": "1"}}),
                    play("Timeout", 3, "9:20", 0, 3, "Timeout #1 by NE.")]},
                {"team": team("MIN"), "result": "TD", "plays": [
                    play("Rushing Touchdown", 3, "6:09", 7, 3, "J.Mason up the middle for 3 yards, TOUCHDOWN.", start={"yardsToEndzone": 3})]},
            ]},
        }

    def test_scoring_list_and_key_plays(self):
        from nfl_bot.live import scoring_and_key_plays
        sp, pk = scoring_and_key_plays(self.summary(), "MIN", "NE", (7, 3))
        self.assertEqual([(r["t"], r["c"], r["as"], r["hs"]) for r in sp], [("NE", "2:41", 0, 3), ("MIN", "6:09", 7, 3)])
        self.assertEqual([r["k"] for r in pk], ["FG", "DOWNS", "TD"])
        fg, downs, td = pk
        self.assertEqual((fg["x"], fg["b"], fg["a"], fg["o"], fg["n"]), ("Andy Borregales 47 Yd Field Goal", [0, 0], [0, 3], "NE", "MIN"))
        self.assertEqual((downs["x"], downs["o"], downs["n"], downs["y0"], downs["y1"]),
                         ("Turnover on downs: K.Cousins pass incomplete short left to A.Jones.", "MIN", "NE", 13, 87))
        self.assertEqual((td["r0"], td["r1"], td["n"]), (2 * 900 + 9 * 60 + 20 - 900, 900 + 369, "NE"))

    def test_live_game_current_drive(self):
        from nfl_bot.live import scoring_and_key_plays
        sm = self.summary()
        last = sm["drives"]["previous"].pop()               # the TD drive is still "current" ...
        last["plays"][0]["id"] = "9"
        sm["drives"]["previous"].append(dict(last))         # ... and also listed last, as ESPN can do live
        sm["drives"]["current"] = last
        _, pk = scoring_and_key_plays(sm, "MIN", "NE", (7, 3))
        self.assertEqual([r["k"] for r in pk], ["FG", "DOWNS", "TD"])   # counted once

    def test_held_when_scores_do_not_reach_the_final(self):
        from nfl_bot.live import scoring_and_key_plays
        self.assertEqual(scoring_and_key_plays(self.summary(), "MIN", "NE", (10, 3)), (None, None))
        self.assertEqual(scoring_and_key_plays(self.summary((7, 0)), "MIN", "NE", (7, 0)), (None, None))  # score went down

    def test_first_sentence(self):
        from nfl_bot.live import _first_sentence
        self.assertEqual(_first_sentence("J.Allen up the middle to NE 1 for no gain (C.Elliss).The Replay Official reviewed it."),
                         "J.Allen up the middle to NE 1 for no gain (C.Elliss).")
        self.assertEqual(_first_sentence("K.Cousins pass deep left intended for T.Hockenson INTERCEPTED by C.Woodson at NE 26. C.Woodson pushed ob."),
                         "K.Cousins pass deep left intended for T.Hockenson INTERCEPTED by C.Woodson at NE 26.")


class Drives(unittest.TestCase):
    """The back of a game card: drive by drive, and one drive play by play."""

    @staticmethod
    def play(text, y, a=0, h=0, kind="Rush", y0=75, y1=None, team="1", **kw):
        return dict({"text": text, "statYardage": y, "type": {"text": kind}, "period": {"number": 1},
                     "clock": {"displayValue": "10:00"}, "awayScore": a, "homeScore": h,
                     "start": {"down": 1, "distance": 10, "yardsToEndzone": y0, "downDistanceText": "1st & 10 at MIN 25", "team": {"id": team}},
                     "end": {"yardsToEndzone": y0 - y if y1 is None else y1, "team": {"id": team}}}, **kw)

    def test_yards_shown_only_when_espn_agrees_with_itself(self):
        from nfl_bot.live import play_yards
        self.assertEqual(play_yards(self.play("J.Mason up the middle to MIN 30 for 5 yards (K.Byard).", 5)), 5)
        self.assertEqual(play_yards(self.play("K.Cousins pass incomplete short left.", 0, kind="Pass Incompletion")), 0)
        # ESPN filed a sack-fumble as an incomplete pass for 0; the text says -5.
        self.assertIsNone(play_yards(self.play("T.DeVito sacked at NE -2 for -5 yards. FUMBLES", 0, kind="Pass Incompletion")))
        # Stat and text agree but the ball didn't move that far.
        self.assertIsNone(play_yards(self.play("J.Mason up the middle for 5 yards.", 5, y1=72)))

    def summary(self):
        team = lambda ab, i: {"abbreviation": ab, "id": i}
        P = self.play
        return {"drives": {"previous": [
            {"id": "d1", "team": team("NE", "2"), "yards": 0, "start": {"yardLine": 25, "text": "NE 25", "period": {"number": 1}, "clock": {"displayValue": "15:00"}},
             "end": {"yardLine": 25}, "offensivePlays": 1, "displayResult": "Field Goal", "isScore": True, "timeElapsed": {"displayValue": "0:40"},
             "plays": [P("A.Borregales 47 yard field goal is GOOD.", 0, 0, 3, kind="Field Goal Good", team="2")]},
            {"id": "d2", "team": team("MIN", "1"), "yards": 75, "start": {"yardLine": 75, "text": "MIN 25", "period": {"number": 1}, "clock": {"displayValue": "9:00"}},
             "end": {"yardLine": 0}, "offensivePlays": 2, "displayResult": "Touchdown", "isScore": True, "timeElapsed": {"displayValue": "3:00"},
             "plays": [P("(Shotgun) C.Lomu reported in as eligible.  K.Cousins pass short right to J.Jefferson for 70 yards (C.Elliss).", 70, 0, 3, kind="Pass Reception"),
                       P("Timeout #1 by NE.", 0, 0, 3, kind="Timeout"),
                       P("J.Mason up the middle for 5 yards, TOUCHDOWN.", 5, 7, 3, kind="Rushing Touchdown", y0=5, scoringPlay=True)]},
        ]}}

    def test_final_go_ahead_drive(self):
        from nfl_bot.live import drive_detail
        dv, dr = drive_detail(self.summary(), "MIN", "NE", (7, 3), True)
        self.assertEqual([(r["t"], r["s"], r["y"], r["r"], r["sc"]) for r in dv],
                         [("NE", "NE 25", 0, "Field Goal", 1), ("MIN", "MIN 25", 75, "Touchdown", 1)])
        self.assertEqual((dr["t"], dr["w"]), ("MIN", "win"))
        self.assertEqual([(p["x"], p["g"]) for p in dr["pl"]],
                         [("K.Cousins pass short right to J.Jefferson for 70 yards (C.Elliss).", 70),
                          ("J.Mason up the middle for 5 yards, TOUCHDOWN.", 5)])          # no timeout row
        self.assertEqual(drive_detail(self.summary(), "MIN", "NE", (14, 3), True), (None, None))   # doesn't reach the final

    def test_live_current_drive_and_kick_rows(self):
        from nfl_bot.live import drive_detail
        sm = self.summary()
        sm["drives"]["current"] = sm["drives"]["previous"][1]
        dv, dr = drive_detail(sm, "MIN", "NE", (7, 3), False)
        self.assertEqual((len(dv), dr["w"], dr["t"]), (2, "cur", "MIN"))
        dv, dr = drive_detail(self.summary(), "MIN", "NE", (7, 3), True)
        fg = drive_detail({"drives": {"previous": self.summary()["drives"]["previous"][:1]}}, "MIN", "NE", (0, 3), True)[1]
        self.assertEqual(fg["pl"][0]["f"], "")          # a kick: no yards to show


class Nflverse(unittest.TestCase):
    def source(self):
        import gzip, io
        from nfl_bot.sources.nflverse import NflverseSource
        rows = ("play_id,week,away_team,home_team,posteam,play_type,yards_gained,penalty,desc\n"
                "100,13,MIN,NE,MIN,pass,70,0,pass for 70\n"
                "200,13,MIN,NE,MIN,run,4,0,run for 5\n"
                "300,13,MIN,NE,MIN,pass,-5,0,sacked for -5\n"
                "100,13,LA,KC,LA,run,3,0,Rams use LA\n")
        buf = io.BytesIO()
        with gzip.GzipFile(fileobj=buf, mode="wb") as f:
            f.write(rows.encode())
        return NflverseSource(opener=lambda url: buf.getvalue())

    def test_reads_games_with_canonical_teams(self):
        src = self.source()
        self.assertEqual(src.game(2026, 13, "MIN", "NE")["200"]["yards"], 4)
        self.assertIn("100", src.game(2026, 13, "LAR", "KC"))
        self.assertIsNone(src.game(2026, 14, "MIN", "NE"))

    def test_second_check_on_yards(self):
        from nfl_bot.live import check_with_nflverse
        dr = {"pl": [{"i": "100", "g": 70, "x": "for 70 yards"},          # agrees: kept
                     {"i": "200", "g": 5, "x": "for 5 yards"},            # disagrees: hidden
                     {"i": "300", "g": None, "x": "sacked for -5 yards"},  # ESPN's stat was wrong, text and NFL agree
                     {"i": "400", "g": 3, "x": "for 3 yards"},            # not in nflverse: left as is
                     {"i": "100", "g": None, "f": "PEN", "x": "penalty"}]}
        out = check_with_nflverse(dr, self.source().game(2026, 13, "MIN", "NE"))
        self.assertEqual([(p["g"], p.get("v")) for p in out["pl"]], [(70, 1), (None, 0), (-5, 1), (3, None), (None, None)])
        self.assertEqual(out["nv"], 1)
        self.assertIsNone(check_with_nflverse(None, {}))


class SourceRanking(unittest.TestCase):
    CARD = ('<div class="d3-l-col__col-12" id="{a}-at-{h}-2026-reg-{w}"><div class="nfl-o-matchup-cards '
            'nfl-o-matchup-cards--{state}" data-gametime="{t}"><div class="nfl-o-matchup-cards__header">'
            '<p><strong>WEEK {w}</strong> <span>{info}</span></p>{score}</div><div class="nfl-o-matchup-cards__body">'
            '<span class="nfl-o-matchup-cards__team-prefix">{pre}</span></div></div></div>')

    def card(self, a, h, w, t, state="pre-game", info="12:00 PM", score="", pre="AT"):
        return self.CARD.format(a=a, h=h, w=w, t=t, state=state, info=info, score=score, pre=pre)

    def test_club_schedule(self):
        from datetime import datetime, timezone
        from nfl_bot.sources.official import parse_schedule
        pts = '<div class="nfl-o-matchup-cards__score"><span class="nfl-o-matchup-cards__score--points">{0}</span></div>'
        page = "".join([
            self.card("bears", "panthers", 1, "09/13/2026 12:00:00 -05:00", "post-game", "FINAL", pts.format("59 - 37"), "AT"),
            self.card("vikings", "bears", 2, "09/20/2026 12:00:00 -05:00", "post-game", "FINAL", pts.format("3 - 9"), "VS"),
            self.card("bears", "dolphins", 14, "12/13/2026 12:00:00 -06:00"),
            self.card("bears", "vikings", 18, "01/10/2027 12:00:00 -06:00", info="TBD"),
            self.card("lions", "bears", 13, "12/06/2026 12:00:00 -06:00"),   # kicked off, not final
        ])
        games = {g.week: g for g in parse_schedule(page, now=datetime(2026, 12, 11, tzinfo=timezone.utc))}
        self.assertEqual(sorted(games), [1, 2, 14])
        self.assertEqual((games[1].away, games[1].home, games[1].away_score, games[1].home_score), ("CHI", "CAR", 59, 37))
        self.assertEqual((games[2].away, games[2].home, games[2].away_score, games[2].home_score), ("MIN", "CHI", 9, 3))
        self.assertEqual((games[14].kickoff, games[14].status), ("2026-12-13T18:00:00Z", "scheduled"))

    def test_primary_cannot_be_outvoted(self):
        from nfl_bot.models import Game
        from nfl_bot.verify import verify_games
        g = lambda hs: [Game(2026, 13, "CHI", "JAX", "2026-12-06T18:00:00Z", "final", hs, 9)]
        club, espn, sdb = ("Official team site", g(27)), ("ESPN", g(28)), ("TheSportsDB", g(28))
        self.assertFalse(verify_games(club, espn, sdb, primary="Official team site")[0].ok)  # held
        r = verify_games(club, ("ESPN", g(27)), sdb, primary="Official team site")[0]
        self.assertTrue(r.ok)
        self.assertEqual(r.sources, ("Official team site", "ESPN"))
        self.assertTrue(verify_games(("ESPN", g(28)), sdb, primary="Official team site")[0].ok)  # club silent

    def test_sources_ranked(self):
        from nfl_bot.bot import TIER_RANK, tier_of
        from nfl_bot.sources.espn import ESPNSource
        from nfl_bot.sources.official import OfficialSiteSource
        from nfl_bot.sources.sportsdb import SportsDBSource
        srcs = [SportsDBSource(), ESPNSource(), OfficialSiteSource({"CHI"}, lambda: (2026, 14))]
        ranked = sorted(srcs, key=lambda s: TIER_RANK[tier_of(s)])
        self.assertEqual([s.name for s in ranked], ["Official team site", "ESPN", "TheSportsDB"])


if __name__ == "__main__":
    unittest.main()
