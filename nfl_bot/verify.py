"""Multi-source verification ("two-factor" check for data).

Each record must be reported identically by at least two independent sources. Only VERIFIED records are stored and may reach the update bar.
Anything else is HELD with the reason and rechecked on the next run.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable

from .models import STAT_FIELDS, ALL_STAT_FIELDS, Game, Injury, PlayerStats

VERIFIED, MISMATCH, SINGLE_SOURCE = "verified", "mismatch", "single_source"


@dataclass
class Result:
    kind: str
    key: str
    status: str
    record: object | None            # agreed record (only when VERIFIED)
    sources: tuple[str, ...]
    diffs: dict = field(default_factory=dict)  # field -> {source: value}

    @property
    def ok(self) -> bool:
        return self.status == VERIFIED


def _eq(a, b) -> bool:
    return a == b


def _kickoff_close(tol_min: int) -> Callable:
    def cmp(a: str, b: str) -> bool:
        if not a or not b:
            return False
        da = datetime.fromisoformat(a.replace("Z", "+00:00"))
        db = datetime.fromisoformat(b.replace("Z", "+00:00"))
        return abs((da - db).total_seconds()) <= tol_min * 60
    return cmp


def game_checks(kickoff_tolerance_min: int = 10) -> dict[str, Callable]:
    return {"kickoff": _kickoff_close(kickoff_tolerance_min), "status": _eq,
            "home_score": _eq, "away_score": _eq}


INJURY_CHECKS = {"status": _eq}
STAT_CHECKS = {f: _eq for f in ALL_STAT_FIELDS}


def _value(rec, f):
    if isinstance(rec, PlayerStats) and f in ALL_STAT_FIELDS:
        return int(rec.get(f))
    return getattr(rec, f)


def _merge(a, b):
    """Primary record, with blank descriptive fields filled from the secondary."""
    fills = {}
    for f in ("position", "detail", "source_id"):
        if hasattr(a, f) and not getattr(a, f) and getattr(b, f, ""):
            fills[f] = getattr(b, f)
    return replace(a, **fills) if fills else a


def _matches(a, b, checks) -> bool:
    return all(cmp(_value(a, f), _value(b, f)) for f, cmp in checks.items())


def cross_verify(kind: str, *sources: tuple[str, list], checks: dict[str, Callable],
                 min_agree: int = 2, primary: str | None = None) -> list[Result]:
    """Publish a record only when at least `min_agree` sources report it identically.

    Sources are given in rank order (primary, secondary, tertiary). With two sources
    both must agree. With three, any two that agree confirm it, so one stale source
    cannot block or publish an item alone; the highest-ranked agreeing source's record
    is the one published. `primary` names the primary source (the official team
    sites): when it reports an item, the item is published only if another source
    agrees with it, never against it (two lower-ranked sources outvoting the team's
    own report hold the item instead).
    """
    maps = [(name, {r.key: r for r in recs}) for name, recs in sources]
    names = [n for n, _ in maps]
    results = []
    for key in sorted(set().union(*(m.keys() for _, m in maps))):
        present = [(n, m[key]) for n, m in maps if key in m]
        if len(present) < min_agree:
            have = [n for n, _ in present]
            results.append(Result(kind, key, SINGLE_SOURCE, None, tuple(have),
                                  {"_missing_from": ", ".join(n for n in names if n not in have)}))
            continue
        group = None
        for i, (_, base) in enumerate(present):
            g = [present[i]] + [p for j, p in enumerate(present) if j != i and _matches(base, p[1], checks)]
            if len(g) >= min_agree:
                group = g
                break
        if group and primary and any(n == primary for n, _ in present) and all(n != primary for n, _ in group):
            group = None                   # the primary disagrees: hold, never publish against it
        if group:
            rec = group[0][1]
            for _, other in group[1:]:
                rec = _merge(rec, other)
            results.append(Result(kind, key, VERIFIED, rec, tuple(n for n, _ in group)))
        else:
            diffs = {}
            for f in checks:
                vals = {n: _value(r, f) for n, r in present}
                if len({str(v) for v in vals.values()}) > 1:
                    diffs[f] = vals
            results.append(Result(kind, key, MISMATCH, None, tuple(n for n, _ in present), diffs))
    return results


def verify_games(*sources, tol=10, primary=None) -> list[Result]:
    return cross_verify("game", *sources, checks=game_checks(tol), primary=primary)


def verify_injuries(*sources, primary=None) -> list[Result]:
    return cross_verify("injury", *sources, checks=INJURY_CHECKS, primary=primary)


def verify_stats(*sources) -> list[Result]:
    return cross_verify("player_stats", *sources, checks=STAT_CHECKS)
