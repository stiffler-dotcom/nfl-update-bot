"""Sync verified data into the website's shared database.

The website (NFL Matchup Lab) cannot call outside APIs, so the bot pushes
documents to it. This module turns the bot's verified data into those documents
and into a list of database writes:

  site/state     season, current fantasy week, when its lineups lock
  site/ticker    update bar items (each confirmed by two or more sources)
  site/rankings  team power rankings + followed-team player rankings
  weeks/w<N>     verified fantasy points for every player in week N

Locking rules for fantasy points:
  * Points come only from verified stat lines of FINAL games.
  * Once a player's points for a week are written they never change.
  * When every game of the week is final and verified, the week is marked
    "final" and is never rewritten. The next week starts at zero (counter reset).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from . import rankings, ticker
from .models import FINAL, POSTPONED, norm_name
from .teams import TEAMS
from .verify import verify_stats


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
            points[player_key(p.team, p.player)] = rankings.fantasy_points(p.stats)
        elif r.status == "mismatch":
            # Sources disagree on a real stat line: points wait until they match.
            key = r.key.split(":", 1)[1]
            pending.append(key)
    return points, sorted(set(pending))


def build_docs(bot, existing: dict, now: datetime | None = None) -> dict[str, dict]:
    now = now or datetime.now(timezone.utc)
    stamp = _now_iso(now)
    cfg, store = bot.cfg, bot.store
    season, week = bot.current_week()

    bot.weekly(season)                                   # season games, rankings
    bot.refresh_games(season, [week, week + 1])
    bot.refresh_injuries()

    docs: dict[str, dict] = {}

    # ---- fantasy weeks (lock + reset) ------------------------------------
    fantasy_week = None
    for w in (week - 1, week, week + 1):
        if w < 1:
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
    held = [h for h in store.held() if any(t in h["key"] for t in cfg.teams)]
    docs["site/ticker"] = {"items": items, "heldCount": len(held), "updatedAt": stamp}

    # ---- rankings ----------------------------------------------------------
    rk_week = store.latest_ranked_week(season)
    team_rows = []
    if rk_week:
        for r in store.team_rankings(season, rk_week):
            team_rows.append({"rank": r["rank"], "team": r["team"], "name": TEAMS[r["team"]],
                              "w": r["wins"], "l": r["losses"], "t": r["ties"],
                              "pd": r["pf"] - r["pa"], "score": r["score"], "prev": r["prev_rank"]})
    history = {}
    for t in cfg.teams:
        history[t] = [{"week": w, "rank": r["rank"]}
                      for w in range(1, (rk_week or 0) + 1)
                      for r in store.team_rankings(season, w) if r["team"] == t]
    pwk = store.latest_ranked_week(season, "player_rankings")
    players = []
    if pwk:
        for r in store.player_rankings(season, pwk):
            if r["rank"] <= 10:
                players.append({"scope": r["scope"], "rank": r["rank"], "player": r["player"],
                                "team": r["team"], "pos": r["position"], "pts": r["points"],
                                "season": r["season_points"], "prev": r["prev_rank"]})
    docs["site/rankings"] = {"week": rk_week, "playerWeek": pwk, "teams": team_rows,
                             "history": history, "players": players, "updatedAt": stamp}
    return docs


def to_ops(docs: dict[str, dict], existing: dict) -> list[dict]:
    ops = []
    for path, data in docs.items():
        op = {"op": "set", "path": path, "data": data}
        ver = (existing.get(path) or {}).get("version")
        if ver:
            op["ifVersion"] = ver
        ops.append(op)
    return ops


def run_sync(bot, existing_path: str | None, out_path: str) -> list[dict]:
    existing = json.load(open(existing_path)) if existing_path else {}
    docs = build_docs(bot, existing)
    ops = to_ops(docs, existing)
    with open(out_path, "w") as f:
        json.dump(ops, f, indent=1)
    return ops
