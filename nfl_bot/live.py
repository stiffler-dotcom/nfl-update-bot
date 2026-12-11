"""This week's games for the site's front page: schedule, live scores, latest play.

Writes one document, site/week:

  {doc: "week", season, week, label, updatedAt,   (doc lets a live run query just this document)
   games: [{id, a, h, k, kv, tv, st, q, as, hs, v, pos, dd, rz, last, lk}]}

  a, h   away and home team          k   kickoff (ISO UTC)
  kv     1 when both sources agree on the kickoff time (else the time may still move)
  tv     broadcast network, as ESPN lists it
  st     pre | in | post | ppd       q   clock text: "Q3 4:12", "Halftime", "Final", "Final/OT"
  as hs  scores (only once a game has started)
  v      1 when two sources agree on the score shown; 0 while only ESPN has it
  pos    team with the ball          dd  down and distance, e.g. "3rd & 4 at CIN 32"
  rz     1 in the red zone           last  the latest play ("score" plays for final games)
  lk     "play" or "score": what `last` describes
  rem    seconds left in regulation while live (0 in overtime), for the page's live win chance
  rec    {team: "W-L(-T)"} from verified final games, shown on the helmets

Live scores and plays come from ESPN while a game is on; TheSportsDB rarely has
in-game scores on its free feed, so a live score carries v=0 until it agrees.
A final score shows as verified once both sources match (the same rule as the
rest of the site). Play descriptions exist only on ESPN and are labelled so.

Win chance is not in this document: the page works it out with the site's own
model (the same formula the Matchups tab uses), from the score, `rem` and `pos`.
"""
from __future__ import annotations

import logging

from .models import FINAL, IN_PROGRESS, POSTPONED
from .sources.espn import BASE
from .teams import canonical_team

log = logging.getLogger("nfl_bot")

ROUND_LABEL = {19: "Wild Card", 20: "Divisional Round", 21: "Conference Championships", 23: "Super Bowl"}


def week_label(week: int) -> str:
    return ROUND_LABEL.get(week, f"Week {week}")


def _scoreboard_url(season: int, week: int) -> str:
    if week > 18:
        return f"{BASE}/scoreboard?seasontype=3&week={week - 18}&dates={season}"
    return f"{BASE}/scoreboard?seasontype=2&week={week}&dates={season}"


def _clock(status: dict, state: str) -> str:
    t = status.get("type") or {}
    if state == "pre":
        return ""
    if state == "post":
        d = t.get("shortDetail") or "Final"
        return "Final/OT" if "OT" in d else "Final"
    name = t.get("name") or ""
    if "HALFTIME" in name:
        return "Halftime"
    if "END_PERIOD" in name:
        p = status.get("period") or 0
        return f"End Q{p}" if p <= 4 else "End OT"
    p = status.get("period") or 0
    clk = status.get("displayClock") or ""
    return (f"Q{p}" if p <= 4 else "OT") + (f" {clk}" if clk else "")


def _tidy(text: str, limit: int = 180) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


def parse_live(data: dict) -> dict[tuple[str, str], dict]:
    """ESPN scoreboard -> {(away, home): live fields}."""
    out = {}
    for ev in data.get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        sides = {c.get("homeAway"): c for c in comp.get("competitors", [])}
        if "home" not in sides or "away" not in sides:
            continue
        home = canonical_team(sides["home"]["team"].get("abbreviation"))
        away = canonical_team(sides["away"]["team"].get("abbreviation"))
        if not home or not away:
            continue
        ids = {str(sides[s]["team"].get("id")): t for s, t in (("home", home), ("away", away))}
        status = ev.get("status") or comp.get("status") or {}
        t = status.get("type") or {}
        state = t.get("state") or "pre"
        name = t.get("name") or ""
        if "POSTPONED" in name or "CANCELED" in name:
            state = "ppd"
        tv = []
        for b in comp.get("broadcasts") or []:
            tv += b.get("names") or []
        sit = comp.get("situation") or {}
        rec = {
            "id": str(ev.get("id", "")), "k": ev.get("date", ""), "st": state,
            "q": _clock(status, state) if state != "ppd" else "Postponed",
            "tv": ", ".join(dict.fromkeys(tv)),
            "as": _int(sides["away"].get("score")), "hs": _int(sides["home"].get("score")),
            "pos": ids.get(str(sit.get("possession") or "")) if state == "in" else None,
            "dd": (sit.get("downDistanceText") or "") if state == "in" else "",
            "rz": 1 if state == "in" and sit.get("isRedZone") else 0,
            "last": _tidy(((sit.get("lastPlay") or {}).get("text")) or "") if state == "in" else "",
            "rem": _remaining(status) if state == "in" else None,
            "ls": _linescores(sides) if state == "post" else None,
        }
        out[(away, home)] = rec
    return out


def _linescores(sides: dict):
    """Points per period, [[away...], [home...]] (Q1-Q4, then overtime), or None."""
    rows = []
    for side in ("away", "home"):
        pts = sorted((ls for ls in sides[side].get("linescores") or [] if _int(ls.get("period")) is not None),
                     key=lambda ls: _int(ls.get("period")))
        vals = [_int(ls.get("value", ls.get("displayValue"))) for ls in pts]
        if len(vals) < 4 or any(v is None for v in vals):
            return None
        rows.append(vals)
    return rows if len(rows[0]) == len(rows[1]) else None


def quarter_scores(ls, away_score, home_score):
    """The quarter scores, only when they add up to the verified final score."""
    if not ls or away_score is None or home_score is None:
        return None
    return ls if (sum(ls[0]), sum(ls[1])) == (away_score, home_score) else None


def _remaining(status: dict) -> int:
    """Seconds left in regulation: 15-minute quarters; 0 once overtime starts."""
    p = _int(status.get("period")) or 1
    clock = status.get("clock")
    try:
        secs = int(float(clock))
    except (TypeError, ValueError):
        mm, _, ss = (status.get("displayClock") or "0:00").partition(":")
        secs = (_int(mm) or 0) * 60 + (_int(ss) or 0)
    if p > 4:
        return 0
    return max(0, (4 - p) * 900 + min(secs, 900))


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def last_play_from_summary(summary: dict, final: bool) -> tuple[str, str]:
    """Latest play (live) or last scoring play (final) from ESPN's game summary."""
    if final:
        sp = summary.get("scoringPlays") or []
        if sp:
            p = sp[-1]
            team = ((p.get("team") or {}).get("abbreviation")) or ""
            team = canonical_team(team) or team
            return _tidy((team + ": " if team else "") + (p.get("text") or "")), "score"
        return "", ""
    drives = summary.get("drives") or {}
    cur = (drives.get("current") or {}).get("plays") or []
    prev = drives.get("previous") or []
    plays = cur or (prev[-1].get("plays") if prev else []) or []
    for p in reversed(plays):
        text = p.get("text") or ""
        if text and text.upper() not in ("END GAME", "END QUARTER", "END OF HALF"):
            return _tidy(text), "play"
    return "", ""


def build_week_doc(bot, season: int, week: int, stamp: str, existing: dict | None = None,
                   fetch=None) -> dict | None:
    """Build site/week. Needs two game sources to answer, ESPN among them (it carries the
    live play), else returns None (page left as is). Kickoffs and finals come from the
    verified store (official club site first); live scores from ESPN, checked against
    the other sources while play is on."""
    espn = bot.source("games", "ESPN")
    if fetch is None:
        src = espn or next((s for s in bot.pairs["games"] if hasattr(s, "fetch")), None)
        fetch = src.fetch if src else None
    pair = bot._fetch_both("games", lambda s: s.games(season, week))
    if not pair:
        return None
    got = dict(pair)
    lead = "ESPN" if "ESPN" in got else pair[0][0]
    espn_games = got[lead]
    check_games = [g for n, gs in pair if n != lead for g in gs]
    try:
        raw = fetch(_scoreboard_url(season, week))
    except Exception as err:
        log.error("live: ESPN scoreboard failed (%s); front page left as it was", err)
        return None
    live = parse_live(raw)
    check: dict = {}
    for c in check_games:
        check.setdefault((c.away, c.home), []).append(c)
    stored = {(g["away"], g["home"]): g for g in bot.store.games(season) if g["week"] == week}
    held = {h["key"] for h in bot.store.held() if h["kind"] == "game"}
    prev_games = {(g.get("a"), g.get("h")): g for g in ((existing or {}).get("games") or [])}

    games = []
    for g in espn_games:
        key = (g.away, g.home)
        lv = live.get(key, {})
        sg = stored.get(key)
        verified_row = sg is not None and f"{season}-W{week}:{g.away}@{g.home}" not in held
        rec = {
            "id": lv.get("id") or g.source_id, "a": g.away, "h": g.home,
            "k": (sg["kickoff"] if verified_row else g.kickoff),
            "kv": 1 if verified_row else 0,
            "tv": lv.get("tv", ""), "st": lv.get("st", "pre"), "q": lv.get("q", ""),
            "as": None, "hs": None, "v": 0, "pos": lv.get("pos"), "dd": lv.get("dd", ""),
            "rz": lv.get("rz", 0), "last": lv.get("last", ""), "lk": "play" if lv.get("last") else "",
        }
        if g.status == POSTPONED:
            rec["st"], rec["q"] = "ppd", "Postponed"
        if rec["st"] in ("in", "post"):
            rec["as"], rec["hs"] = lv.get("as"), lv.get("hs")
            if verified_row and sg["status"] == FINAL and sg["home_score"] is not None:
                rec["as"], rec["hs"], rec["v"] = sg["away_score"], sg["home_score"], 1
            else:
                if any(c.status in (IN_PROGRESS, FINAL) and (c.away_score, c.home_score) == (rec["as"], rec["hs"])
                       for c in check.get(key, ())):
                    rec["v"] = 1
        # Play text: the scoreboard's lastPlay while live; for a final game, its last
        # scoring play (fetched once, then kept from the page's current document).
        old = prev_games.get(key) or {}
        summary = None

        def summ():
            nonlocal summary
            if summary is None:
                summary = _summary(fetch, rec["id"])
            return summary

        rec["rem"] = lv.get("rem") if rec["st"] == "in" else None
        # Score after each quarter (finals only): ESPN's line score, kept only when it adds up
        # to the final that the official club site and the other sources agreed on.
        rec["ls"] = quarter_scores(lv.get("ls"), rec["as"], rec["hs"]) if rec["st"] == "post" and rec["v"] else None
        if rec["st"] == "post":
            if old.get("st") == "post" and old.get("lk") == "score" and old.get("last"):
                rec["last"], rec["lk"] = old["last"], "score"
            else:
                rec["last"], rec["lk"] = last_play_from_summary(summ(), True)
        elif rec["st"] == "in" and not rec["last"]:
            rec["last"], rec["lk"] = last_play_from_summary(summ(), False)
        games.append(rec)
    games.sort(key=lambda r: (r["k"], r["a"]))
    teams = {t for g in games for t in (g["a"], g["h"])}
    return {"doc": "week", "season": season, "week": week, "label": week_label(week), "games": games,
            "rec": records(bot.store.games(season), held, teams), "updatedAt": stamp}


def records(stored_games, held_keys, teams) -> dict[str, str]:
    """Regular-season W-L(-T) from verified final games only (what the helmets show)."""
    w, l, t = {}, {}, {}
    for g in stored_games:
        if g["week"] > 18 or g["status"] != FINAL or g["home_score"] is None:
            continue
        if f'{g["season"]}-W{g["week"]}:{g["away"]}@{g["home"]}' in held_keys:
            continue
        for me, mine, theirs in ((g["home"], g["home_score"], g["away_score"]), (g["away"], g["away_score"], g["home_score"])):
            d = w if mine > theirs else l if mine < theirs else t
            d[me] = d.get(me, 0) + 1
    return {k: f"{w.get(k, 0)}-{l.get(k, 0)}" + (f"-{t[k]}" if t.get(k) else "") for k in sorted(teams)}


def _summary(fetch, event_id) -> dict:
    if not event_id:
        return {}
    try:
        return fetch(f"{BASE}/summary?event={event_id}") or {}
    except Exception as err:
        log.warning("live: summary for %s failed (%s)", event_id, err)
        return {}


def front_week(bot) -> tuple[int, int]:
    """The week the front page shows: ESPN's current week (the Pro Bowl break shows the Super Bowl)."""
    season, cur = bot.current_week()
    return season, (23 if cur == 22 else cur)


def run_live(bot, out_path: str, query_files: list[str] | None = None) -> list[dict]:
    """Game-time refresh: rebuild only site/week. Writes nothing unless both sources answered."""
    from .site_sync import _now_iso, load_query_files, to_ops
    import json
    existing = load_query_files(query_files)
    season, week = front_week(bot)
    doc = build_week_doc(bot, season, week, _now_iso(), (existing.get("site/week") or {}).get("data"))
    ops = to_ops({"site/week": doc}, existing) if doc else []
    with open(out_path, "w") as f:
        json.dump(ops, f, indent=1)
    if doc:
        n_in = sum(g["st"] == "in" for g in doc["games"])
        n_post = sum(g["st"] == "post" for g in doc["games"])
        log.info("live: %s, %d in progress, %d final of %d", doc["label"], n_in, n_post, len(doc["games"]))
    return ops
