"""SQLite storage. Only verified records are written to the data tables."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from .models import Game, Injury, PlayerStats
from .verify import Result

SCHEMA = """
CREATE TABLE IF NOT EXISTS games (
  key TEXT PRIMARY KEY, season INT, week INT, home TEXT, away TEXT, kickoff TEXT,
  status TEXT, home_score INT, away_score INT, detail TEXT, sources TEXT, verified_at TEXT);
CREATE TABLE IF NOT EXISTS injuries (
  key TEXT PRIMARY KEY, player TEXT, team TEXT, position TEXT, status TEXT, detail TEXT,
  sources TEXT, verified_at TEXT);
CREATE TABLE IF NOT EXISTS player_stats (
  key TEXT PRIMARY KEY, season INT, week INT, player TEXT, team TEXT, position TEXT,
  stats TEXT, sources TEXT, verified_at TEXT);
CREATE TABLE IF NOT EXISTS held (
  kind TEXT, key TEXT, status TEXT, sources TEXT, diffs TEXT, checked_at TEXT,
  PRIMARY KEY (kind, key));
CREATE TABLE IF NOT EXISTS team_rankings (
  season INT, week INT, rank INT, team TEXT, score REAL, wins INT, losses INT, ties INT,
  pf INT, pa INT, prev_rank INT, PRIMARY KEY (season, week, team));
CREATE TABLE IF NOT EXISTS player_rankings (
  season INT, week INT, scope TEXT, rank INT, player TEXT, team TEXT, position TEXT,
  points REAL, season_points REAL, prev_rank INT,
  PRIMARY KEY (season, week, scope, player, team));
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ---- writes -------------------------------------------------------------
    def save_results(self, results: list[Result], *, replace_injuries_for: set[str] | None = None):
        ts = now_iso()
        with self.db:
            kinds = {r.kind for r in results}
            for k in kinds:  # held list reflects the latest check only
                self.db.execute("DELETE FROM held WHERE kind=?", (k,))
            if replace_injuries_for is not None:
                # Injury list is a snapshot: players no longer verified-injured drop off.
                q = ",".join("?" * len(replace_injuries_for))
                self.db.execute(f"DELETE FROM injuries WHERE team IN ({q})", tuple(replace_injuries_for))
            for r in results:
                src = ",".join(r.sources)
                if not r.ok:
                    self.db.execute("INSERT OR REPLACE INTO held VALUES (?,?,?,?,?,?)",
                                    (r.kind, r.key, r.status, src, json.dumps(r.diffs, default=str), ts))
                elif isinstance(r.record, Game):
                    g = r.record
                    self.db.execute("INSERT OR REPLACE INTO games VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                                    (g.key, g.season, g.week, g.home, g.away, g.kickoff, g.status,
                                     g.home_score, g.away_score, g.detail, src, ts))
                elif isinstance(r.record, Injury):
                    i = r.record
                    self.db.execute("INSERT OR REPLACE INTO injuries VALUES (?,?,?,?,?,?,?,?)",
                                    (i.key, i.player, i.team, i.position, i.status, i.detail, src, ts))
                elif isinstance(r.record, PlayerStats):
                    p = r.record
                    self.db.execute("INSERT OR REPLACE INTO player_stats VALUES (?,?,?,?,?,?,?,?,?)",
                                    (p.key, p.season, p.week, p.player, p.team, p.position,
                                     json.dumps(p.stats), src, ts))

    def save_team_rankings(self, season, week, rows):
        with self.db:
            self.db.execute("DELETE FROM team_rankings WHERE season=? AND week=?", (season, week))
            self.db.executemany("INSERT INTO team_rankings VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                [(season, week, r["rank"], r["team"], r["score"], r["wins"], r["losses"],
                                  r["ties"], r["pf"], r["pa"], r["prev_rank"]) for r in rows])

    def save_player_rankings(self, season, week, rows):
        with self.db:
            self.db.execute("DELETE FROM player_rankings WHERE season=? AND week=?", (season, week))
            self.db.executemany("INSERT INTO player_rankings VALUES (?,?,?,?,?,?,?,?,?,?)",
                                [(season, week, r["scope"], r["rank"], r["player"], r["team"], r["position"],
                                  r["points"], r["season_points"], r["prev_rank"]) for r in rows])

    # ---- reads --------------------------------------------------------------
    def q(self, sql, args=()):
        return [dict(r) for r in self.db.execute(sql, args)]

    def games(self, season):
        return self.q("SELECT * FROM games WHERE season=? ORDER BY kickoff", (season,))

    def injuries(self, teams):
        q = ",".join("?" * len(teams))
        return self.q(f"SELECT * FROM injuries WHERE team IN ({q}) ORDER BY team, status, player", tuple(teams))

    def player_stats(self, season, teams, through_week):
        q = ",".join("?" * len(teams))
        rows = self.q(f"SELECT * FROM player_stats WHERE season=? AND week<=? AND team IN ({q})",
                      (season, through_week, *teams))
        for r in rows:
            r["stats"] = json.loads(r["stats"])
        return rows

    def has_position(self, season, week, position) -> bool:
        return bool(self.q("SELECT 1 FROM player_stats WHERE season=? AND week=? AND position=? LIMIT 1",
                           (season, week, position)))

    def team_rankings(self, season, week):
        return self.q("SELECT * FROM team_rankings WHERE season=? AND week=? ORDER BY rank", (season, week))

    def latest_ranked_week(self, season, table="team_rankings"):
        r = self.q(f"SELECT MAX(week) w FROM {table} WHERE season=?", (season,))
        return r[0]["w"] if r and r[0]["w"] else None

    def player_rankings(self, season, week, scope=None):
        if scope:
            return self.q("SELECT * FROM player_rankings WHERE season=? AND week=? AND scope=? ORDER BY rank",
                          (season, week, scope))
        return self.q("SELECT * FROM player_rankings WHERE season=? AND week=? ORDER BY scope, rank",
                      (season, week))

    def held(self):
        return self.q("SELECT * FROM held ORDER BY kind, key")
