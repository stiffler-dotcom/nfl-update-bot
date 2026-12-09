"""Weekly team power rankings and player rankings, built only from verified data."""
from __future__ import annotations

from collections import defaultdict

from .models import FINAL, POSITIONS
from .teams import TEAMS

# Half-PPR style scoring used to compare players across a week.
SCORING = {"pass_yds": 0.04, "pass_td": 4, "pass_int": -2, "rush_yds": 0.1, "rush_td": 6,
           "rec": 0.5, "rec_yds": 0.1, "rec_td": 6, "fum_lost": -2}


# ESPN standard kicker and team defense scoring.
K_SCORING = {"fg_0_39": 3, "fg_40_49": 4, "fg_50": 5, "fg_miss": -1, "xp": 1, "xp_miss": -1}
DST_SCORING = {"sack": 1, "def_int": 2, "fum_rec": 2, "def_td": 6, "safety": 2}
# (upper bound inclusive, points): points allowed, then yards allowed.
PA_TIERS = ((0, 5), (6, 4), (13, 3), (17, 1), (27, 0), (34, -1), (45, -3), (10**9, -5))
YA_TIERS = ((99, 5), (199, 3), (299, 2), (349, 0), (399, -1), (449, -3), (499, -5), (549, -6), (10**9, -7))


def _tier(value: float, tiers) -> int:
    return next(p for top, p in tiers if value <= top)


def fantasy_points(stats: dict, position: str = "", pts_allow: int | None = None) -> float:
    """Offense: half PPR. K and DST: ESPN standard. A defense needs its points
    allowed (the opponent's verified final score)."""
    if position == "K":
        return float(sum(float(stats.get(k) or 0) * w for k, w in K_SCORING.items()))
    if position == "DST":
        pts = sum(float(stats.get(k) or 0) * w for k, w in DST_SCORING.items())
        pts += _tier(float(stats.get("yds_allow") or 0), YA_TIERS)
        return float(pts + (_tier(pts_allow, PA_TIERS) if pts_allow is not None else 0))
    return round(sum(float(stats.get(k) or 0) * w for k, w in SCORING.items()), 2)


def team_power_rankings(games: list[dict], through_week: int, prev: dict[str, int] | None = None) -> list[dict]:
    """Rank all 32 teams. A rank is only meaningful relative to the whole league.

    score = 45% win pct + 25% point differential + 15% strength of schedule + 15% last-3 form
    """
    finals = [g for g in games if g["status"] == FINAL and g["week"] <= through_week]
    rec = {t: {"wins": 0, "losses": 0, "ties": 0, "pf": 0, "pa": 0, "opps": [], "results": []} for t in TEAMS}
    for g in sorted(finals, key=lambda g: (g["week"], g["kickoff"])):
        for me, opp, mine, theirs in ((g["home"], g["away"], g["home_score"], g["away_score"]),
                                      (g["away"], g["home"], g["away_score"], g["home_score"])):
            r = rec[me]
            r["pf"] += mine
            r["pa"] += theirs
            r["opps"].append(opp)
            res = 1.0 if mine > theirs else 0.0 if mine < theirs else 0.5
            r["results"].append(res)
            r["wins" if res == 1 else "losses" if res == 0 else "ties"] += 1

    def wpct(t):
        n = len(rec[t]["results"])
        return sum(rec[t]["results"]) / n if n else 0.5

    rows = []
    for t, r in rec.items():
        n = len(r["results"])
        pdpg = (r["pf"] - r["pa"]) / n if n else 0.0
        sos = sum(wpct(o) for o in r["opps"]) / n if n else 0.5
        last3 = r["results"][-3:]
        form = sum(last3) / len(last3) if last3 else 0.5
        score = (0.45 * wpct(t) + 0.25 * (0.5 + max(-0.5, min(0.5, pdpg / 28)))
                 + 0.15 * sos + 0.15 * form)
        rows.append({"team": t, "score": round(score * 100, 2), "wins": r["wins"], "losses": r["losses"],
                     "ties": r["ties"], "pf": r["pf"], "pa": r["pa"], "_pd": r["pf"] - r["pa"]})
    rows.sort(key=lambda x: (-x["score"], -x["_pd"], x["team"]))
    for i, row in enumerate(rows, 1):
        row["rank"] = i
        row["prev_rank"] = (prev or {}).get(row["team"])
        del row["_pd"]
    return rows


def player_rankings(stat_rows: list[dict], week: int, prev: dict[tuple, int] | None = None) -> list[dict]:
    """Rank players for `week`, overall and by position, using verified stats only.

    Ties on weekly points are broken by season-to-date points.
    """
    season_pts: dict[tuple, float] = defaultdict(float)
    week_rows: dict[tuple, dict] = {}
    for r in stat_rows:
        ident = (r["player"], r["team"])
        pts = fantasy_points(r["stats"])
        season_pts[ident] += pts
        if r["week"] == week and r["position"] in POSITIONS:
            week_rows[ident] = {"player": r["player"], "team": r["team"], "position": r["position"],
                                "points": pts}
    out = []
    for scope in ("ALL", *POSITIONS):
        pool = [dict(v) for v in week_rows.values() if scope == "ALL" or v["position"] == scope]
        pool.sort(key=lambda x: (-x["points"], -season_pts[(x["player"], x["team"])], x["player"]))
        for i, row in enumerate(pool, 1):
            ident = (row["player"], row["team"])
            row.update(scope=scope, rank=i, season_points=round(season_pts[ident], 2),
                       prev_rank=(prev or {}).get((scope, *ident)))
            out.append(row)
    return out
