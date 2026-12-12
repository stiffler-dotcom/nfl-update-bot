"""nflverse play-by-play: an independent second check on play yardage.

nflverse publishes every play of the season, built from the NFL's own game stats
feed (GSIS), as one file per season on GitHub. It is updated after games (about
once a day), not live, so it checks final games. ESPN's play ids are the event id
followed by the same GSIS play id, so the two line up play for play.
"""
from __future__ import annotations

import csv
import gzip
import io
import logging
import os
import time
import urllib.request
from pathlib import Path

from ..teams import canonical_team

log = logging.getLogger("nfl_bot")

URL = "https://github.com/nflverse/nflverse-data/releases/download/pbp/play_by_play_{season}.csv.gz"
_KEEP = ("play_id", "posteam", "play_type", "yards_gained", "penalty", "desc")


class NflverseSource:
    name = "nflverse"
    tier = "tertiary"

    def __init__(self, cache_dir: Path | None = None, ttl: float = 3 * 3600, opener=None):
        self.cache_dir, self.ttl = cache_dir, ttl
        self.opener = opener or (lambda url: urllib.request.urlopen(url, timeout=60).read())
        self._games: dict[int, dict] = {}

    def _raw(self, season: int) -> bytes:
        cache = self.cache_dir / f"nflverse_pbp_{season}.csv.gz" if self.cache_dir else None
        if cache and cache.exists() and time.time() - cache.stat().st_mtime < self.ttl:
            return cache.read_bytes()
        data = self.opener(URL.format(season=season))
        if cache:
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, cache)
        return data

    def season(self, season: int) -> dict:
        """{(week, away, home): {play_id: {posteam, play_type, yards, penalty, desc}}}."""
        if season not in self._games:
            games: dict = {}
            rows = csv.DictReader(io.TextIOWrapper(gzip.GzipFile(fileobj=io.BytesIO(self._raw(season))), "utf-8"))
            for r in rows:
                try:
                    week = int(r["week"])
                except (TypeError, ValueError):
                    continue
                away, home = canonical_team(r.get("away_team")), canonical_team(r.get("home_team"))
                pid = (r.get("play_id") or "").split(".")[0]
                if not away or not home or not pid:
                    continue
                try:
                    yards = int(float(r["yards_gained"])) if r.get("yards_gained") not in (None, "", "NA") else None
                except ValueError:
                    yards = None
                games.setdefault((week, away, home), {})[pid] = {
                    "posteam": canonical_team(r.get("posteam")), "play_type": r.get("play_type") or "",
                    "yards": yards, "penalty": r.get("penalty") == "1", "desc": r.get("desc") or ""}
            self._games[season] = games
        return self._games[season]

    def game(self, season: int, week: int, away: str, home: str) -> dict | None:
        try:
            return self.season(season).get((week, away, home))
        except Exception as err:
            log.warning("nflverse: play-by-play for %s unavailable (%s)", season, err)
            self._games.setdefault(season, {})
            return None
