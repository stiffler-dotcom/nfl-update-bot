"""Player pool for the website's Fantasy tab (trade analyzer for ESPN leagues).

Everything here comes from verified data only: stat lines both sources agreed
on, final scores, and injury statuses confirmed by two sources.

Docs written (one per position keeps each write small):
  site/fp-QB, site/fp-RB, site/fp-WR, site/fp-TE, site/fp-K, site/fp-DST
      {"pos", "through": last stats week, "players": [[name, team, status, weeks]]}
      weeks[i] is week i+1: null (no stat line: bye, inactive) or half-PPR points,
      or [half-PPR points, receptions] when the player had catches. The page
      converts to full PPR (+0.5 a catch) or standard (-0.5 a catch).
      Kickers and team defenses (named like "Bears D/ST") use ESPN standard
      scoring, the same in every format.
  site/fp-meta
      {"through", "next": first week still to play, "last": last fantasy week,
       "sched": {team: [opponent or "" for a bye, ...] for weeks next..last},
       "def": {team: {pos: matchup factor}}}
      A factor above 1 means that defense has allowed more points than average
      to the position (an easier matchup), below 1 harder. Clamped to 0.8-1.2.
"""
from __future__ import annotations

import json

from .models import FINAL, norm_name
from .rankings import fantasy_points
from .teams import TEAMS

POSITIONS = ("QB", "RB", "WR", "TE", "K", "DST")
# How many players per position the page gets (by season points): enough for
# any 10-14 team league's rosters and waiver wire.
CAP = {"QB": 40, "RB": 85, "WR": 110, "TE": 40, "K": 34, "DST": 32}
LAST_FANTASY_WEEK = 17


def build_docs(store, season: int, next_week: int, stamp: str) -> dict[str, dict]:
    stats = store.player_stats(season, set(TEAMS), 99)
    if not stats:
        return {}
    through = max(s["week"] for s in stats)
    games = store.games(season)
    opp = {}
    for g in games:
        opp[(g["week"], g["home"])] = g["away"]
        opp[(g["week"], g["away"])] = g["home"]
    # Late-season kickoff times are often still to be set (flex scheduling), so the two
    # sources disagree on the time while agreeing on the matchup. The schedule only
    # needs the opponent, so a game held for nothing but its kickoff time still counts.
    for h in store.held():
        if h["kind"] != "game" or not h["key"].startswith(f"{season}-W"):
            continue
        try:
            fields = set(json.loads(h["diffs"]))
        except (ValueError, TypeError):
            continue
        if fields != {"kickoff"}:
            continue
        wk, teams = h["key"][len(f"{season}-W"):].split(":", 1)
        away, home = teams.split("@")
        opp.setdefault((int(wk), home), away)
        opp.setdefault((int(wk), away), home)
    final_games = {(g["week"], t) for g in games if g["status"] == FINAL for t in (g["home"], g["away"])}
    # Points each team allowed in each final game (a defense's points-allowed tier).
    pts_allowed = {}
    for g in games:
        if g["status"] == FINAL:
            pts_allowed[(g["week"], g["home"])] = g["away_score"]
            pts_allowed[(g["week"], g["away"])] = g["home_score"]

    # ---- players ----------------------------------------------------------------
    players: dict[tuple, dict] = {}
    allowed: dict[tuple, float] = {}          # (week, defense, pos) -> points allowed
    for s in stats:
        pos = s["position"]
        if pos not in POSITIONS:
            continue
        if pos == "DST":
            pa = pts_allowed.get((s["week"], s["team"]))
            if pa is None:
                continue                    # game not final and verified yet
            pts = fantasy_points(s["stats"], "DST", pa)
        else:
            pts = round(fantasy_points(s["stats"], pos), 1)
        rec = int(s["stats"].get("rec") or 0)
        key = (norm_name(s["player"]), pos)
        p = players.setdefault(key, {"name": s["player"], "pos": pos, "weeks": {}, "team": s["team"], "tw": 0})
        p["weeks"][s["week"]] = (pts, rec)
        if s["week"] >= p["tw"]:
            p["team"], p["tw"] = s["team"], s["week"]
        d = opp.get((s["week"], s["team"]))
        if d and (s["week"], s["team"]) in final_games:
            allowed[(s["week"], d, pos)] = allowed.get((s["week"], d, pos), 0.0) + pts

    status = {(norm_name(i["player"]), i["team"]): i["status"] for i in store.injuries(set(TEAMS))}

    docs = {}
    for pos in POSITIONS:
        rows = [p for p in players.values() if p["pos"] == pos]
        rows.sort(key=lambda p: -sum(v[0] for v in p["weeks"].values()))
        out = []
        for p in rows[:CAP[pos]]:
            weeks = []
            for w in range(1, through + 1):
                v = p["weeks"].get(w)
                weeks.append(None if v is None else (v[0] if not v[1] else [v[0], v[1]]))
            out.append([p["name"], p["team"], status.get((norm_name(p["name"]), p["team"]), ""), weeks])
        docs[f"site/fp-{pos}"] = {"pos": pos, "through": through, "players": out, "updatedAt": stamp}

    # ---- matchup factors ----------------------------------------------------------
    by_def: dict[tuple, list] = {}
    for (w, d, pos), v in allowed.items():
        by_def.setdefault((d, pos), []).append(v)
    factors: dict[str, dict] = {}
    for pos in POSITIONS:
        vals = [v for (d, p), vs in by_def.items() if p == pos for v in vs]
        avg = sum(vals) / len(vals) if vals else 0
        for t in TEAMS:
            vs = by_def.get((t, pos), [])
            f = (sum(vs) / len(vs) / avg) if vs and avg else 1.0
            factors.setdefault(t, {})[pos] = round(max(0.8, min(1.2, f)), 2)

    last = LAST_FANTASY_WEEK
    sched = {t: [opp.get((w, t), "") for w in range(next_week, last + 1)] for t in sorted(TEAMS)}
    docs["site/fp-meta"] = {"through": through, "next": next_week, "last": last,
                            "sched": sched, "def": factors, "updatedAt": stamp}
    return docs
