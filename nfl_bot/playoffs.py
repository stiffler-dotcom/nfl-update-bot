"""Playoff picture and bracket, from verified games checked against ESPN's standings.

Two independent views of the race must agree before anything is shown:

  * Records, seeds and clinches computed here from games two sources verified
    (ESPN scoreboard and TheSportsDB), with the NFL's tiebreaking steps.
  * ESPN's own standings: wins/losses/ties, playoff seed and clinch mark.

A seed is shown only when both put the same team there and its record matches.
Otherwise the slot is marked pending and lists both candidates. A clinch is shown
only to the level both confirm. The math here is strict (no tiebreakers), so it
can trail ESPN by a week when a spot is clinched through a tiebreaker.

Postseason games (weeks 19 Wild Card, 20 Divisional, 21 Conference, 23 Super
Bowl) come from the same verified games table. Seven teams per conference: the
four division winners are seeds 1-4, the #1 seed has a bye, and after the Wild
Card round the #1 seed plays the lowest seed left.
"""
from __future__ import annotations

import math
import random

from .models import FINAL, IN_PROGRESS, POSTPONED
from .teams import DIVISIONS, conference

REGULAR_WEEKS = 18
GAMES = 17
ROUNDS = {19: "WC", 20: "DIV", 21: "CONF", 23: "SB"}
CONFS = ("AFC", "NFC")
# Clinch levels, each implying the ones before it.
LEVEL = {"": 0, "x": 1, "y": 2, "1": 3}


def division_of(team: str) -> str:
    return next(d for d, ts in DIVISIONS.items() if team in ts)


# ---------------------------------------------------------------------------- records
class Records:
    def __init__(self, games):
        self.r = {t: {"w": 0, "l": 0, "t": 0, "pf": 0, "pa": 0, "res": []} for ts in DIVISIONS.values() for t in ts}
        for g in games:
            if g["week"] > REGULAR_WEEKS or g["status"] != FINAL:
                continue
            h, a, hs, as_ = g["home"], g["away"], g["home_score"], g["away_score"]
            if hs is None or as_ is None or h not in self.r or a not in self.r:
                continue
            for t, o, f, ag in ((h, a, hs, as_), (a, h, as_, hs)):
                x = self.r[t]
                res = 1.0 if f > ag else 0.0 if f < ag else 0.5
                x["w" if res == 1 else "l" if res == 0 else "t"] += 1
                x["pf"] += f
                x["pa"] += ag
                x["res"].append((o, res))

    def played(self, t):
        x = self.r[t]
        return x["w"] + x["l"] + x["t"]

    def rec(self, t):
        x = self.r[t]
        return f'{x["w"]}-{x["l"]}' + (f'-{x["t"]}' if x["t"] else "")

    def pct(self, t, vs=None):
        res = [r for o, r in self.r[t]["res"] if vs is None or o in vs]
        return sum(res) / len(res) if res else 0.0

    def n_vs(self, t, vs):
        return sum(1 for o, _ in self.r[t]["res"] if o in vs)

    def min_pct(self, t):
        x = self.r[t]
        return (x["w"] + 0.5 * x["t"]) / GAMES

    def max_pct(self, t):
        x = self.r[t]
        return (x["w"] + 0.5 * x["t"] + (GAMES - self.played(t))) / GAMES

    def _combined(self, opps):
        w = g = 0.0
        for o in opps:
            x = self.r[o]
            w += x["w"] + 0.5 * x["t"]
            g += self.played(o)
        return w / g if g else 0.0

    def sov(self, t):
        return self._combined([o for o, r in self.r[t]["res"] if r == 1])

    def sos(self, t):
        return self._combined([o for o, _ in self.r[t]["res"]])

    def net(self, t):
        x = self.r[t]
        return x["pf"] - x["pa"]


# ---------------------------------------------------------------------------- tiebreakers
def _h2h(R, teams):
    if len(teams) == 2:
        a, b = teams
        return {a: R.pct(a, {b}) if R.n_vs(a, {b}) else 0.5, b: R.pct(b, {a}) if R.n_vs(b, {a}) else 0.5}
    return {t: R.pct(t, set(teams) - {t}) if R.n_vs(t, set(teams) - {t}) else 0.5 for t in teams}


def _sweep(R, teams):
    """Wild card head-to-head for 3+ teams: only a clean sweep (or being swept) counts."""
    if len(teams) == 2:
        return _h2h(R, teams)
    out = {}
    for t in teams:
        others = [o for o in teams if o != t]
        if all(R.n_vs(t, {o}) and R.pct(t, {o}) == 1 for o in others):
            out[t] = 1
        elif all(R.n_vs(t, {o}) and R.pct(t, {o}) == 0 for o in others):
            out[t] = -1
        else:
            out[t] = 0
    return out


def _common(R, teams, minimum=0):
    sets = [{o for o, _ in R.r[t]["res"]} for t in teams]
    common = set.intersection(*sets) - set(teams)
    if any(R.n_vs(t, common) < minimum for t in teams) or not common:
        return {t: 0 for t in teams}
    return {t: R.pct(t, common) for t in teams}


def _conf(R, t):
    return {o for ts in [ts for d, ts in DIVISIONS.items() if d.startswith(conference(t))] for o in ts}


def _div(R, t):
    return set(DIVISIONS[division_of(t)])


DIV_STEPS = [
    _h2h,
    lambda R, ts: {t: R.pct(t, _div(R, t) - {t}) for t in ts},
    lambda R, ts: _common(R, ts),
    lambda R, ts: {t: R.pct(t, _conf(R, t)) for t in ts},
    lambda R, ts: {t: R.sov(t) for t in ts},
    lambda R, ts: {t: R.sos(t) for t in ts},
    lambda R, ts: {t: R.net(t) for t in ts},
]
WC_STEPS = [
    _sweep,
    lambda R, ts: {t: R.pct(t, _conf(R, t)) for t in ts},
    lambda R, ts: _common(R, ts, minimum=4),
    lambda R, ts: {t: R.sov(t) for t in ts},
    lambda R, ts: {t: R.sos(t) for t in ts},
    lambda R, ts: {t: R.net(t) for t in ts},
]


def _best(R, teams, steps):
    """The team that wins a tie. When a step drops some teams, start over with the rest."""
    teams = sorted(teams)
    while len(teams) > 1:
        for step in steps:
            vals = step(R, teams)
            top = max(vals.values())
            lead = [t for t in teams if vals[t] == top]
            if len(lead) < len(teams):
                teams = lead
                break
        else:
            return teams[0]          # nothing separates them: a coin toss; alphabetical here
    return teams[0]


def _order(R, teams, pick):
    """Order teams by win percentage, breaking each tie with `pick`."""
    left, out = list(teams), []
    while left:
        top = max(R.pct(t) for t in left)
        tied = [t for t in left if R.pct(t) == top]
        t = pick(tied)
        out.append(t)
        left.remove(t)
    return out


def division_order(R, div):
    return _order(R, DIVISIONS[div], lambda tied: _best(R, tied, DIV_STEPS))


def seed_order(R, conf):
    """All 16 teams of a conference in seed order (1-4 division winners, 5-7 wild cards)."""
    divs = [d for d in DIVISIONS if d.startswith(conf)]
    rank_in_div = {}
    for d in divs:
        for i, t in enumerate(division_order(R, d)):
            rank_in_div[t] = i

    def wc_pick(tied):
        # First keep only the best team of each division, then the wild card steps.
        keep = [t for t in tied if not any(o != t and division_of(o) == division_of(t)
                                           and rank_in_div[o] < rank_in_div[t] for o in tied)]
        return _best(R, keep, WC_STEPS)

    winners = [t for t in rank_in_div if rank_in_div[t] == 0]
    rest = [t for t in rank_in_div if rank_in_div[t] > 0]
    return _order(R, winners, wc_pick) + _order(R, rest, wc_pick)


# ---------------------------------------------------------------------------- clinching
def clinch(R, conf):
    """Strict clinch marks from the records alone: '1' top seed, 'y' division,
    'x' playoff spot, 'e' eliminated, '' none. Ties in the standings count against
    the team, so these never claim more than is certain."""
    teams = [t for d, ts in DIVISIONS.items() if d.startswith(conf) for t in ts]
    divs = [d for d in DIVISIONS if d.startswith(conf)]
    out = {}
    for t in teams:
        lo, hi = R.min_pct(t), R.max_pct(t)
        others = [o for o in teams if o != t]
        rivals = [o for o in DIVISIONS[division_of(t)] if o != t]
        if all(R.max_pct(o) < lo for o in others):
            out[t] = "1"
            continue
        if all(R.max_pct(o) < lo for o in rivals):
            out[t] = "y"
            continue
        # Most non-division-winners that could finish at or above t: per division,
        # every team that can reach t except one (that division's winner).
        can = sum(max(0, sum(1 for o in DIVISIONS[d] if o != t and R.max_pct(o) >= lo) - 1) for d in divs)
        if can <= 2:
            out[t] = "x"
            continue
        must = sum(max(0, sum(1 for o in DIVISIONS[d] if o != t and R.min_pct(o) > hi) - 1) for d in divs)
        no_div = any(R.min_pct(o) > hi for o in rivals)
        out[t] = "e" if no_div and must >= 3 else ""
    return out


# ---------------------------------------------------------------------------- playoff odds
SIMS = 2000
HOME_EDGE = 1.5      # points
SPREAD_SD = 13.0     # points: how far a final margin strays from the expected one


def _rating(R, t):
    """Points better than an average team, from point differential per game,
    pulled toward zero early in the season (as if 3 average games were played)."""
    return R.net(t) / (R.played(t) + 3)


def odds(games, sims=SIMS, seed=0):
    """Each team's chance (0-100, one decimal) of making the playoffs, by playing out the rest of
    the regular season `sims` times. A game's winner is drawn from the two teams'
    ratings plus home field; ties are not simulated. Seeds and tiebreakers are the
    same as the playoff picture's. A fixed seed keeps the numbers steady between
    updates when no game has finished."""
    reg = [g for g in games if g["week"] <= REGULAR_WEEKS]
    done = [g for g in reg if g["status"] == FINAL and g["home_score"] is not None and g["away_score"] is not None]
    left = [g for g in reg if g not in done and g.get("status") != POSTPONED]
    R = Records(done)
    teams = list(R.r)
    if not left:
        made = {t for c in CONFS for t in seed_order(R, c)[:7]}
        return {t: 100 if t in made else 0 for t in teams}
    rate = {t: _rating(R, t) for t in teams}
    chance = []
    for g in left:
        h, a = g["home"], g["away"]
        if h not in rate or a not in rate:
            continue
        z = (rate[h] - rate[a] + (0 if g.get("neutral") else HOME_EDGE)) / SPREAD_SD
        chance.append((g, 0.5 * (1 + math.erf(z / math.sqrt(2)))))
    rng = random.Random(seed)
    count = dict.fromkeys(teams, 0)
    for _ in range(sims):
        sim = list(done)
        for g, p in chance:
            w, l = (24, 17) if rng.random() < p else (17, 24)    # a typical one-score result
            sim.append(dict(g, status=FINAL, home_score=w, away_score=l))
        S = Records(sim)
        for c in CONFS:
            for t in seed_order(S, c)[:7]:
                count[t] += 1
    # The strict clinch math settles the ends: 100 only when clinched, 0 only when
    # eliminated; otherwise the number stays strictly between (shown as >99% / <1%).
    marks = {**clinch(R, "AFC"), **clinch(R, "NFC")}
    out = {}
    for t in teams:
        m = marks.get(t, "")
        out[t] = 100 if m in ("x", "y", "1") else 0 if m == "e" else \
            min(99.9, max(0.1, round(100 * count[t] / sims, 1)))
    return out


def espn_level(mark: str) -> str:
    """ESPN's clinch marks: * home field, z bye, y division, x playoffs, e eliminated."""
    return {"*": "1", "z": "1", "y": "y", "x": "x", "e": "e"}.get((mark or "").strip().lower(), "")


def confirmed(ours: str, theirs: str) -> str:
    if ours == "e" or theirs == "e":
        return "e" if ours == theirs == "e" else ""
    lv = min(LEVEL.get(ours, 0), LEVEL.get(theirs, 0))
    return next(k for k, v in LEVEL.items() if v == lv)


# ---------------------------------------------------------------------------- the document
def _game_between(games, week, a, b):
    for g in games:
        if g["week"] == week and {g["home"], g["away"]} == {a, b}:
            return g
    return None


def _match(games, week, hi, lo, seeds):
    """One bracket game: hi is the higher seed (home team), lo the lower seed."""
    m = {"h": hi, "a": lo, "hs": seeds.get(hi), "as": seeds.get(lo),
         "hp": None, "ap": None, "st": "", "k": "", "w": None}
    if hi and lo:
        g = _game_between(games, week, hi, lo)
        if g:
            m["k"] = g["kickoff"]
            m["st"] = g["status"]
            if g["status"] in (FINAL, IN_PROGRESS):
                pts = {g["home"]: g["home_score"], g["away"]: g["away_score"]}
                m["hp"], m["ap"] = pts.get(hi), pts.get(lo)
            if g["status"] == FINAL and m["hp"] is not None and m["hp"] != m["ap"]:
                m["w"] = hi if m["hp"] > m["ap"] else lo
    return m


def bracket(games, seeds_by_conf):
    """{AFC: {bye, wc[3], div[2], conf}, NFC: {...}, sb} from final seeds and verified games."""
    out = {}
    champs = {}
    for conf in CONFS:
        order = seeds_by_conf.get(conf) or []
        seed = {t: i + 1 for i, t in enumerate(order) if t}
        s = lambda n: order[n - 1] if len(order) >= n else None
        wc = [_match(games, 19, s(2), s(7), seed), _match(games, 19, s(3), s(6), seed),
              _match(games, 19, s(4), s(5), seed)]
        if all(m["w"] for m in wc) and s(1):
            left = sorted([s(1)] + [m["w"] for m in wc], key=lambda t: seed[t])
            div = [_match(games, 20, left[0], left[3], seed), _match(games, 20, left[1], left[2], seed)]
        else:
            div = [_match(games, 20, s(1), None, seed), _match(games, 20, None, None, seed)]
        if all(m["w"] for m in div):
            a, b = sorted([m["w"] for m in div], key=lambda t: seed[t])
            cf = _match(games, 21, a, b, seed)
        else:
            cf = _match(games, 21, None, None, seed)
        champs[conf] = cf["w"]
        out[conf] = {"bye": s(1), "wc": wc, "div": div, "conf": cf}
    out["sb"] = _match(games, 23, champs["AFC"], champs["NFC"], {})
    return out


def _has_picks(pk) -> bool:
    if not isinstance(pk, dict):
        return False
    return bool(pk.get("sb")) or any(
        (pk.get(c) or {}).get("conf") or any((pk.get(c) or {}).get("wc") or [])
        or (pk.get(c) or {}).get("div") for c in CONFS)


def build_doc(store, season, standings, stamp, existing=None, collections=()):
    """site/playoffs (and, once picks lock, site/brk-lock). Returns {} without standings."""
    if not standings:
        return {}
    games = store.games(season)
    R = Records(games)
    reg = [g for g in games if g["week"] <= REGULAR_WEEKS]
    season_done = (len(reg) == 272 and all(g["status"] == FINAL for g in reg)
                   and all(R.played(t) == GAMES for t in R.r))
    through = max([g["week"] for g in reg if g["status"] == FINAL] or [0])
    conf_doc, final_seeds, all_ok = {}, {}, True
    for conf in CONFS:
        ours = seed_order(R, conf)
        espn = sorted([t for t in ours if (standings.get(t) or {}).get("seed")],
                      key=lambda t: standings[t]["seed"])
        marks = clinch(R, conf)
        if season_done:   # every game played: the seeds themselves settle each clinch
            marks = {t: ("1" if i == 0 else "y" if i < 4 else "x" if i < 7 else "e") for i, t in enumerate(ours)}
        rec_ok = {t: (lambda e: e and (e["w"], e["l"], e["t"]) ==
                      (R.r[t]["w"], R.r[t]["l"], R.r[t]["t"]))(standings.get(t)) for t in ours}

        def row(i, t):
            e = standings.get(t) or {}
            return {"t": t, "rec": R.rec(t), "st": confirmed(marks[t], espn_level(e.get("clincher")))}

        seeds = []
        for i in range(7):
            a, b = ours[i], espn[i] if i < len(espn) else None
            if a == b and rec_ok[a]:
                seeds.append(dict(row(i, a), s=i + 1))
            else:
                all_ok = False
                seeds.append({"s": i + 1, "t": None, "p": 1,
                              "alt": [x for x in dict.fromkeys([b, a]) if x]})
        shown = {x["t"] for x in seeds if x["t"]}
        hunt = [dict(row(i, t)) for i, t in enumerate(ours) if i >= 7 and t not in shown and rec_ok[t]]
        conf_doc[conf] = {"seeds": seeds, "hunt": hunt}
        final_seeds[conf] = [x["t"] for x in seeds]
    final = season_done and all_ok
    br = bracket(games, final_seeds) if final else None
    first = sorted(g["kickoff"] for g in games if g["week"] == 19 and g["kickoff"])
    lock_at = first[0] if first and final else None
    # Last week's seeds, so the page can say who moved. Kept until another week finishes.
    before = ((existing or {}).get("site/playoffs") or {}).get("data") or {}
    prev = before.get("prev")
    if before.get("season") == season and before.get("through") is not None and before["through"] < through:
        prev = {"through": before["through"],
                **{c: [x.get("t") for x in ((before.get("conf") or {}).get(c) or {}).get("seeds", [])] for c in CONFS}}
    if prev and prev.get("through", 0) >= through:
        prev = None
    doc = {"season": season, "through": through, "final": final, "conf": conf_doc,
           "br": br, "champ": (br or {}).get("sb", {}).get("w"), "lockAt": lock_at,
           "prev": prev, "updatedAt": stamp}
    if not final:
        # Chance to make the playoffs, from simulating the rest of the season (a model,
        # unlike the seeds above). Seeded by season and week so it holds steady until a
        # game changes the picture.
        doc["odds"] = odds(games, seed=season * 100 + through)
    docs = {"site/playoffs": doc}

    # Bracket challenge: once the first Wild Card game kicks off, keep a copy of every
    # bracket as it stood. Scores use this copy, so later edits never count.
    existing = existing or {}
    prev_lock = (existing.get("site/brk-lock") or {}).get("data")
    if lock_at and stamp >= lock_at and not (prev_lock and prev_lock.get("season") == season) \
            and "brackets" in collections:
        picks = {}
        for path, row_ in existing.items():
            if path.startswith("brackets/"):
                d = row_.get("data") or {}
                if d.get("season") != season:
                    continue
                # Each person keeps up to three brackets ("b"); older records hold one.
                lst = d.get("b") if isinstance(d.get("b"), list) else [d]
                for n, b in enumerate(lst[:3], 1):
                    if isinstance(b, dict) and _has_picks(b.get("picks")):
                        picks[f'{path.split("/", 1)[1]}:{n}'] = {
                            "picks": b["picks"], "field": b.get("field"), "tb": b.get("tb")}
        docs["site/brk-lock"] = {"season": season, "at": stamp, "entries": picks}
    return docs
