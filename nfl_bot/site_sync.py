"""Sync verified data into the website's shared database.

The website (NFL Matchup Lab) cannot call outside APIs, so the bot pushes
documents to it. This module turns the bot's verified data into those documents
and into a list of database writes:

  site/state     season, current fantasy week, when its lineups lock
  ticker/{TEAM}  update bar items about one team (each confirmed by two or more sources)
  site/rankings  team power rankings, divisions and rank history
  site/rk-NFC, site/rk-AFC  player rankings for each conference's teams and divisions
  weeks/w<N>     verified fantasy points for every player in week N
  site/playoffs  playoff seeds, clinches and the bracket (see playoffs.py)
  site/brk-lock  everyone's bracket picks as they stood when the playoffs began
  site/week      the front page: this week's schedule, live scores and latest play (see live.py)

Locking rules for fantasy points:
  * Points come only from verified stat lines of FINAL games.
  * Once a player's points for a week are written they never change.
  * When every game of the week is final and verified, the week is marked
    "final" and is never rewritten. The next week starts at zero (counter reset).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import logging

from . import fantasy_pool, live, playoffs, rankings, ticker
from .models import FINAL, POSTPONED, norm_name
from .teams import DIVISIONS, TEAMS, conference, div_scope
from .verify import verify_stats


log = logging.getLogger("nfl_bot")
GRACE_HOURS = 40   # Monday night kickoff + 40 h = about midday Wednesday ET


def player_key(team: str, name: str) -> str:
    return f"{team}:{norm_name(name)}"


def _now_iso(now=None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def week_games(store, season, week):
    return [g for g in store.games(season) if g["week"] == week]


def week_complete(store, season, week) -> bool:
    games = week_games(store, season, week)
    held = [h for h in store.held() if h["kind"] == "game" and h["key"].startswith(f"{season}-W{week}:")]
    return bool(games) and not held and all(g["status"] in (FINAL, POSTPONED) for g in games)


def fantasy_points_for_week(bot, season, week):
    """Verified half-PPR points for every player with a verified line in a FINAL game."""
    pair = bot._fetch_both("stats", lambda s: s.player_stats(season, week, None))
    if not pair:
        return None
    results = verify_stats(*pair)
    bot.store.save_results(results)
    points, pending = {}, []
    for r in results:
        if r.ok:
            p = r.record
            if p.position in ("K", "DST"):
                continue        # the old league page scored offense only
            points[player_key(p.team, p.player)] = rankings.fantasy_points(p.stats)
        elif r.status == "mismatch" and not r.key.endswith(" dst"):
            # Sources disagree on a real stat line: points wait until they match.
            key = r.key.split(":", 1)[1]
            pending.append(key)
    return points, sorted(set(pending))


def build_docs(bot, existing: dict, now: datetime | None = None) -> dict[str, dict]:
    now = now or datetime.now(timezone.utc)
    stamp = _now_iso(now)
    cfg, store = bot.cfg, bot.store
    season, cur = bot.current_week()
    week = min(cur, playoffs.REGULAR_WEEKS)              # fantasy stops at the regular season

    bot.weekly(season)                                   # season games, rankings
    # This week through week 18: the trade analyzer's schedule and the playoff race.
    bot.refresh_games(season, range(week, playoffs.REGULAR_WEEKS + 1))
    if cur >= playoffs.REGULAR_WEEKS:                    # playoff games, once the last week is here
        bot.refresh_games(season, sorted(playoffs.ROUNDS))
    bot.refresh_injuries()

    docs: dict[str, dict] = {}

    # ---- fantasy weeks (lock + reset) ------------------------------------
    fantasy_week = None
    # Never go back before the week the site is already on (earlier weeks are settled).
    floor = ((existing.get("site/state") or {}).get("data") or {}).get("week") or 1
    for w in (week - 1, week, week + 1):
        if w < max(1, floor) or w > playoffs.REGULAR_WEEKS:
            continue
        path = f"weeks/w{w}"
        prev = (existing.get(path) or {}).get("data") or {}
        if prev.get("status") == "final":
            continue                                     # locked forever
        games = week_games(store, season, w)
        if not games:
            continue
        done = week_complete(store, season, w)
        if any(g["status"] == FINAL for g in games):
            got = fantasy_points_for_week(bot, season, w)
            if got is None:
                if fantasy_week is None and not done:
                    fantasy_week = w
                continue
            new_pts, pending = got
        else:
            new_pts, pending = {}, []
        points = dict(new_pts)
        points.update(prev.get("points") or {})          # already-written points never change
        finals = sum(g["status"] in (FINAL, POSTPONED) for g in games)
        # A week locks once every game is final and verified. Stat lines the sources
        # still disagree on get until GRACE_HOURS after the last kickoff to match;
        # after that the week locks anyway and those lines score nothing.
        last_kick = max(datetime.fromisoformat(g["kickoff"].replace("Z", "+00:00")) for g in games)
        grace_over = (now - last_kick).total_seconds() >= GRACE_HOURS * 3600
        final = done and (not pending or grace_over)
        docs[path] = {
            "season": season, "week": w, "status": "final" if final else "live",
            "points": points, "pending": [k for k in pending if k not in points],
            "gamesFinal": finals, "gamesTotal": len(games),
            "lockedAt": stamp if final else None, "updatedAt": stamp,
        }
        if not final and fantasy_week is None:
            fantasy_week = w
    if fantasy_week is None:
        fantasy_week = week + 1

    kicks = sorted(g["kickoff"] for g in week_games(store, season, fantasy_week))
    docs["site/state"] = {
        "season": season, "week": fantasy_week, "lockAt": kicks[0] if kicks else None,
        "teams": sorted(cfg.teams), "updatedAt": stamp,
    }

    # ---- update bar --------------------------------------------------------
    items = ticker.build_items(store, cfg, season, now)
    for team, feed in ticker.team_feeds(items, cfg.covered).items():
        # The page shows type, text and sources; the team is the doc itself.
        slim = [{"type": i["type"], "text": i["text"], "verified_by": i["verified_by"]} for i in feed]
        docs[f"ticker/{team}"] = {"team": team, "items": slim, "updatedAt": stamp}

    # ---- rankings ----------------------------------------------------------
    rk_week = store.latest_ranked_week(season)
    team_rows = []
    if rk_week:
        for r in store.team_rankings(season, rk_week):
            team_rows.append({"rank": r["rank"], "team": r["team"], "name": TEAMS[r["team"]],
                              "w": r["wins"], "l": r["losses"], "t": r["ties"],
                              "pd": r["pf"] - r["pa"], "score": r["score"], "prev": r["prev_rank"]})
    history = {}
    for t in sorted(cfg.ranked):
        history[t] = [{"week": w, "rank": r["rank"]}
                      for w in range(1, (rk_week or 0) + 1)
                      for r in store.team_rankings(season, w) if r["team"] == t]
    pwk = store.latest_ranked_week(season, "player_rankings")
    players = {"NFC": [], "AFC": []}
    if pwk:
        for r in store.player_rankings(season, pwk):
            # Per team: overall top 10. Each division's combined list: top 15.
            if (r["scope"] == "ALL" and r["rank"] <= 10) or (r["scope"].startswith("DIV") and r["rank"] <= 15):
                players[conference(r["team"])].append(
                    {"scope": r["scope"], "rank": r["rank"], "player": r["player"], "team": r["team"],
                     "pos": r["position"], "pts": r["points"], "season": r["season_points"],
                     "prev": r["prev_rank"]})
    docs["site/rankings"] = {"week": rk_week, "playerWeek": pwk, "teams": team_rows,
                             "divisions": [{"name": d, "conf": d.split()[0], "scope": div_scope(d),
                                            "teams": DIVISIONS[d]} for d in cfg.rank_divisions],
                             "history": history, "updatedAt": stamp}
    for conf, rows in players.items():
        docs[f"site/rk-{conf}"] = {"conf": conf, "playerWeek": pwk, "players": rows, "updatedAt": stamp}

    # ---- fantasy trade analyzer player pool ---------------------------------
    docs.update(fantasy_pool.build_docs(store, season, fantasy_week, stamp))

    # ---- playoff picture and bracket ---------------------------------------
    standings = None
    if getattr(bot, "standings_src", None):
        try:
            standings = bot.standings_src.standings(season)
        except Exception as err:          # without ESPN's standings nothing is confirmed
            log.error("standings: %s failed (%s); playoff page left as it was", bot.standings_src.name, err)
    docs.update(playoffs.build_doc(store, season, standings, stamp, existing,
                                   existing.get("_collections", set())))

    # ---- front page: this week's games -------------------------------------
    try:
        fseason, fweek = live.front_week(bot)
        wk = live.build_week_doc(bot, fseason, fweek, stamp, (existing.get("site/week") or {}).get("data"))
        if wk:
            docs["site/week"] = wk
    except Exception as err:
        log.error("front page: %s; left as it was", err)
    return docs


_VOLATILE = {"updatedAt", "lockedAt", "verified_at"}


def _norm(v):
    """Drop timestamps and treat 52.0 and 52 alike (the database stores whole floats as ints)."""
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items() if k not in _VOLATILE}
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _same(a: dict, b: dict) -> bool:
    return json.dumps(_norm(a or {}), sort_keys=True) == json.dumps(_norm(b or {}), sort_keys=True)


def to_ops(docs: dict[str, dict], existing: dict) -> list[dict]:
    ops = []
    for path, data in docs.items():
        prev = existing.get(path)
        if prev and _same(prev.get("data"), data):
            continue                      # nothing new: leave the document alone
        op = {"op": "set", "path": path, "data": data}
        ver = (existing.get(path) or {}).get("version")
        if ver:
            op["ifVersion"] = ver
        ops.append(op)
    return ops


def load_query_files(specs: list[str]) -> dict:
    """Read saved database query results, given as COLLECTION=FILE.

    Each file holds one JSON object per line with id, data and version, as the
    artifact database's query tool saves them.
    """
    existing = {"_collections": set()}
    for spec in specs or []:
        coll, path = spec.split("=", 1)
        existing["_collections"].add(coll)
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                existing[f"{coll}/{row['id']}"] = {"version": row.get("version"), "data": row.get("data") or {}}
    return existing


def run_sync(bot, existing_path: str | None, out_path: str, query_files: list[str] | None = None) -> list[dict]:
    existing = json.load(open(existing_path)) if existing_path else {}
    existing.update(load_query_files(query_files))
    docs = build_docs(bot, existing)
    ops = to_ops(docs, existing)
    with open(out_path, "w") as f:
        json.dump(ops, f, indent=1)
    return ops
