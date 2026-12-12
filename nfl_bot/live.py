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
  dv     drive by drive (once started): [{t team, p/c start quarter and clock, s start spot,
         n plays, y net yards (None unless they match the start and end spots), tm time,
         r result, sc 1 if it scored}]
  dr     one drive in full for the back of the card: the current drive while live (w "cur"),
         or the winner's go-ahead-for-good drive once final (w "win"); same fields as dv plus
         pl [{p, c, dd down and distance, x play text, g yards (None unless ESPN's stat field,
         the play text and the change in field position agree), k play type, s 1 if it scored,
         f "PEN" for a play wiped out by a penalty, "INT"/"FUM" for a turnover, "" for a kick,
         i the NFL's play id, v 1/0 when nflverse agrees/disagrees on the yards}];
         nv 1 once the drive was checked against nflverse (final games, a day or so after)

Live scores and plays come from ESPN while a game is on; TheSportsDB rarely has
in-game scores on its free feed, so a live score carries v=0 until it agrees.
A final score shows as verified once both sources match (the same rule as the
rest of the site). Play descriptions exist only on ESPN and are labelled so.

Win chance is not in this document: the page works it out with the site's own
model (the same formula the Matchups tab uses), from the score, `rem` and `pos`.
"""
from __future__ import annotations

import re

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


_ADMIN = ("timeout", "end period", "end of half", "end of game", "two-minute", "end quarter")
_PREFIX = re.compile(r"^\s*(\((shotgun|no huddle|no huddle, shotgun|pistol)\)\s*)+", re.I)


def _secs(clock) -> int | None:
    clock = clock or {}
    if clock.get("value") is not None and _int(clock.get("value")) is not None:
        return _int(clock.get("value"))
    mm, _, ss = (clock.get("displayValue") or "").partition(":")
    if _int(mm) is None:
        return None
    return _int(mm) * 60 + (_int(ss) or 0)


def _game_left(period: int, secs: int) -> int:
    """Seconds left in the game for the model: regulation time, or the overtime clock."""
    return max(0, (4 - period) * 900 + min(secs, 900)) if period <= 4 else max(0, secs)


def _first_sentence(text: str, limit: int = 140) -> str:
    """'K.Cousins pass ... INTERCEPTED by C.Woodson at NE 26. C.Woodson pushed ob ...' -> first sentence."""
    text = " ".join(text.split())
    text = re.split(r"\s*(?:The Replay Official|Replay Assistant|The ruling on the field|The play was reviewed)", text)[0]
    m = re.search(r"\b[A-Z]{2,3} \d{1,2}\.(?=\s)|[a-z)\]]\.(?=\s+[A-Z])", text[30:])
    if m:
        text = text[: 30 + m.end()]
    return _tidy(text, limit)


def _short_clock(secs: int) -> str:
    return f"{secs // 60}:{secs % 60:02d}"


def scoring_and_key_plays(summary: dict, away: str, home: str, final_score: tuple[int, int]):
    """Scoring plays (who scored, when, score after) and candidate key plays for the
    page's "play of the game" (final) or "biggest swing so far" (live): every scoring play and turnover, with the score, time
    left, and who had the ball and where, before and after it. The page rates each
    with the site's own win model and shows the one that moved the winner most.

    Returned only when the scoring plays step up to the given score (the verified final,
    or the current score of a live game); else (None, None).
    """
    ids = {}
    for c in ((summary.get("header") or {}).get("competitions") or [{}])[0].get("competitors") or []:
        t = canonical_team(((c.get("team") or {}).get("abbreviation")))
        if t:
            ids[str(c.get("id") or (c.get("team") or {}).get("id"))] = t
    other = {away: home, home: away}

    sp = []
    for x in summary.get("scoringPlays") or []:
        team = canonical_team(((x.get("team") or {}).get("abbreviation")))
        per, secs = _int((x.get("period") or {}).get("number")), _secs(x.get("clock"))
        a, h = _int(x.get("awayScore")), _int(x.get("homeScore"))
        if team not in other or per is None or secs is None or a is None or h is None:
            return None, None
        sp.append({"p": per, "c": _short_clock(secs), "t": team, "k": ((x.get("type") or {}).get("abbreviation")) or "",
                   "x": _tidy(x.get("text") or "", 140), "as": a, "hs": h})
    steps = [(0, 0)] + [(r["as"], r["hs"]) for r in sp]
    if steps[-1] != tuple(final_score) or any(b[0] < a[0] or b[1] < a[1] for a, b in zip(steps, steps[1:])):
        return None, None
    nice = {(r["p"], r["c"], r["as"], r["hs"]): r["x"] for r in sp}

    pk, prev = [], (0, 0, 1, 3600)          # away, home, period, game seconds left before the play
    drives = summary.get("drives") or {}
    seen_ids = set()
    for d in (drives.get("previous") or []) + ([drives["current"]] if drives.get("current") else []):
        offense = canonical_team(((d.get("team") or {}).get("abbreviation")))
        plays = d.get("plays") or []
        real = [p for p in plays if not any(w in ((p.get("type") or {}).get("text") or "").lower() for w in _ADMIN)]
        last_real = real[-1] if real else None
        for p in plays:
            pid = p.get("id")
            if pid is not None:
                if pid in seen_ids:
                    continue            # a live game's current drive can repeat the last one listed
                seen_ids.add(pid)
            kind = ((p.get("type") or {}).get("text") or "")
            per, secs = _int((p.get("period") or {}).get("number")), _secs(p.get("clock"))
            a, h = _int(p.get("awayScore")), _int(p.get("homeScore"))
            if per is None or secs is None or a is None or h is None or offense not in other:
                continue
            left = _game_left(per, secs)
            b_as, b_hs, _, b_left = prev
            prev = (a, h, per, left)
            low = kind.lower()
            if any(w in low for w in _ADMIN):
                continue
            scored = (a, h) != (b_as, b_hs)
            missed = "field goal missed" in low or "blocked" in low
            downs = d.get("result") == "DOWNS" and p is last_real
            turnover = bool(p.get("isTurnover")) or "interception" in low or "fumble recovery (opponent)" in low
            if not (scored or missed or downs or turnover):
                continue
            if scored:
                scorer = away if a > b_as else home
                safety = (a - b_as if scorer == away else h - b_hs) == 2 and "safety" in (low + (p.get("text") or "").lower())
                after = scorer if safety else other[scorer]
                k = "SAF" if safety else ("TD" if (a - b_as) + (h - b_hs) >= 6 else "FG")
            else:
                after = other[offense]
                k = "INT" if "interception" in low else "FUM" if "fumble" in low else "DOWNS" if downs else "MISS"
            st, en = p.get("start") or {}, p.get("end") or {}
            y0 = _int(st.get("yardsToEndzone"))
            y1 = None
            if not scored:
                ye, et = _int(en.get("yardsToEndzone")), ids.get(str(((en.get("team") or {}).get("id"))))
                if ye is not None:
                    y1 = ye if et == after else 100 - ye
            text = nice.get((per, _short_clock(secs), a, h)) or _first_sentence(_PREFIX.sub("", p.get("text") or ""))
            if k == "DOWNS":
                text = "Turnover on downs: " + text
            pk.append({"p": per, "c": _short_clock(secs), "k": k, "x": text,
                       "b": [b_as, b_hs], "a": [a, h], "r0": b_left, "r1": left,
                       "o": offense, "n": after, "y0": y0, "y1": y1})
    return sp, pk


_YDS = re.compile(r"for (-?\d+) yards?|for no gain|(-?\d+) yards? (?:pass|run)\b", re.I)


def _text_yards(text: str):
    m = _YDS.search(text or "")
    if not m:
        return None
    if "no gain" in m.group(0).lower():
        return 0
    return int(m.group(1) or m.group(2))


def play_yards(p: dict, home_id: str | None = None):
    """Yards gained on a play, shown only when ESPN's own numbers agree with each other:
    the stat field, the yardage in the play text, and (when the same team keeps the ball
    and there's no penalty) the change in field position. Else None: shown without a number."""
    y = _int(p.get("statYardage"))
    text = p.get("text") or ""
    if y is None:
        return None
    ty = _text_yards(text)
    kind = ((p.get("type") or {}).get("text") or "").lower()
    if ty is None:
        # No number in the text: only an incomplete pass or a spike is a known 0.
        return 0 if y == 0 and ("incomplet" in kind or "incomplete" in text.lower()) and "sack" not in text.lower() else None
    if ty != y:
        return None
    st, en = p.get("start") or {}, p.get("end") or {}
    same = str((st.get("team") or {}).get("id")) == str((en.get("team") or {}).get("id"))
    y0, y1 = _int(st.get("yardsToEndzone")), _int(en.get("yardsToEndzone"))
    if same and y0 is not None and y1 is not None and "penalty" not in text.lower() and not p.get("scoringPlay"):
        if y0 - y1 != y:
            return None
    return y


def _drive_yards(d: dict, offense: str, home: str):
    """The drive's net yards, kept only when they match its start spot and where it ended:
    ESPN's drive end spot, or (since that is often the start of the last play) the spot
    after its last real play."""
    y = _int(d.get("yards"))
    s = _int((d.get("start") or {}).get("yardLine"))
    if y is None or s is None:
        return None
    ends = [_int((d.get("end") or {}).get("yardLine"))]
    real = [p for p in d.get("plays") or [] if not any(w in ((p.get("type") or {}).get("text") or "").lower() for w in _ADMIN)]
    if real:
        ends.append(_int((real[-1].get("end") or {}).get("yardLine")))
    return y if any(e is not None and (e - s if offense == home else s - e) == y for e in ends) else None


_NOISE = re.compile(r"\s*\*\*\s*Injury Update:.*$|[A-Z][\w.'-]+ reported in as eligible\.\s*", re.I)


def _clean_play(text: str) -> str:
    """Play text without formation tags, eligible-receiver notices or injury updates."""
    return _PREFIX.sub("", _NOISE.sub(" ", text or "")).strip()


_NO_GAIN_KINDS = ("kickoff", "field goal", "extra point", "punt", "two-point", "kneel", "spike")


def _drive_row(d: dict, offense: str, home: str) -> dict:
    st = d.get("start") or {}
    secs = _secs(st.get("clock"))
    return {"t": offense, "p": _int((st.get("period") or {}).get("number")),
            "c": _short_clock(secs) if secs is not None else "", "s": st.get("text") or "",
            "n": _int(d.get("offensivePlays")), "y": _drive_yards(d, offense, home),
            "tm": ((d.get("timeElapsed") or {}).get("displayValue")) or "",
            "r": d.get("displayResult") or "", "sc": 1 if d.get("isScore") else 0}


def _drive_plays(d: dict, event_id: str = "") -> list[dict]:
    out = []
    for p in d.get("plays") or []:
        kind = ((p.get("type") or {}).get("text") or "")
        if any(w in kind.lower() for w in _ADMIN) or not (p.get("text") or "").strip():
            continue
        secs = _secs(p.get("clock"))
        st = p.get("start") or {}
        low, text = kind.lower(), p.get("text") or ""
        row = {"p": _int((p.get("period") or {}).get("number")),
               "c": _short_clock(secs) if secs is not None else "",
               "dd": st.get("downDistanceText") or "" if _int(st.get("down")) else "",
               "x": _tidy(_clean_play(text), 280),
               "g": play_yards(p), "k": kind, "s": 1 if p.get("scoringPlay") else 0}
        # Kicks have no gain to show; a penalty that wiped out the play shows as a penalty.
        if "no play" in text.lower() or "nullified" in text.lower():
            row["g"], row["f"] = None, "PEN"
        elif "interception" in low:
            row["g"], row["f"] = None, "INT"     # a turnover: the yards in its text are the return
        elif "opp" in low and "fumble" in low:
            row["g"], row["f"] = None, "FUM"
        elif any(w in low for w in _NO_GAIN_KINDS) and "kneel" not in low:
            row["g"], row["f"] = None, ""
        pid = str(p.get("id") or "")
        if event_id and pid.startswith(str(event_id)) and len(pid) > len(str(event_id)):
            row["i"] = pid[len(str(event_id)):]       # the NFL's own play id (GSIS), as nflverse has it
        out.append(row)
    return out


def drive_detail(summary: dict, away: str, home: str, score: tuple[int, int], final: bool, event_id: str = ""):
    """Drive by drive for the back of a game card, plus one drive in full, play by play:
    the current drive while live, or the winning team's go-ahead-for-good drive once final.

    Returned only when the drives' running score ends at the given score (the verified
    final, or the current score while live); else (None, None)."""
    other = {away: home, home: away}
    drives = summary.get("drives") or {}
    seen, rows, raw = set(), [], []
    for d in (drives.get("previous") or []) + ([drives["current"]] if drives.get("current") else []):
        did = d.get("id")
        if did is not None:
            if did in seen:
                continue
            seen.add(did)
        offense = canonical_team(((d.get("team") or {}).get("abbreviation")))
        if offense not in other:
            continue
        sc = None
        for p in reversed(d.get("plays") or []):
            a, h = _int(p.get("awayScore")), _int(p.get("homeScore"))
            if a is not None and h is not None:
                sc = (a, h)
                break
        raw.append((d, offense, sc))
        rows.append(_drive_row(d, offense, home))
    if not raw:
        return None, None
    last = next((sc for _, _, sc in reversed(raw) if sc is not None), None)
    if last != tuple(score):
        return None, None
    full = None
    if not final:
        cur = drives.get("current")
        if cur and canonical_team(((cur.get("team") or {}).get("abbreviation"))) in other:
            offense = canonical_team(cur["team"]["abbreviation"])
            full = dict(_drive_row(cur, offense, home), w="cur", pl=_drive_plays(cur, event_id))
    else:
        a_f, h_f = score
        winner = away if a_f > h_f else home if h_f > a_f else None
        if winner:
            lead = lambda s: (s[0] - s[1]) if winner == away else (s[1] - s[0])
            before, pick = (0, 0), None
            for d, offense, sc in raw:
                if sc is None:
                    continue
                if sc != before and lead(sc) > 0 and lead(before) <= 0:
                    pick = (d, offense)
                before = sc
            if pick and pick[1] == winner:
                full = dict(_drive_row(pick[0], winner, home), w="win", pl=_drive_plays(pick[0], event_id))
    return rows, full



def check_with_nflverse(dr: dict | None, nv_game: dict | None) -> dict | None:
    """Second check on a final game's drive, play by play, against nflverse (the NFL's
    own stats feed). A play's yards stay only when nflverse has the same number; a play
    ESPN contradicted itself on is shown when nflverse matches the yards in ESPN's play
    text. Marks dr["nv"] = 1 once checked; each play gets v = 1 (agrees) or 0 (doesn't)."""
    if not dr or not nv_game:
        return dr
    for p in dr.get("pl") or []:
        row = nv_game.get(p.get("i") or "")
        if row is None or "f" in p:
            continue
        ny = row["yards"]
        if p["g"] is not None:
            p["v"] = 1 if ny == p["g"] else 0
            if ny != p["g"]:
                p["g"] = None
        elif ny is not None and _text_yards(p["x"]) == ny and not row["penalty"]:
            p["g"], p["v"] = ny, 1
        else:
            p["v"] = 0
    dr["nv"] = 1
    return dr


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
            # Fetched once per final game, then kept from the page's current document.
            pbp = getattr(bot, "pbp", None)
            nv_week = 22 if week == 23 else week          # nflverse numbers the Super Bowl week 22
            old_dr = old.get("dr")
            settled = not old_dr or old_dr.get("nv") or pbp is None or not pbp.game(season, nv_week, g.away, g.home)
            if old.get("st") == "post" and "sp" in old and "dv" in old and settled and old.get("as") == rec["as"] and old.get("hs") == rec["hs"]:
                rec["sp"], rec["pk"] = old.get("sp"), old.get("pk")
                rec["dv"], rec["dr"] = old.get("dv"), old.get("dr")
                rec["last"], rec["lk"] = old.get("last", ""), old.get("lk", "")
            else:
                rec["last"], rec["lk"] = last_play_from_summary(summ(), True)
                if rec["v"] and rec["as"] is not None:
                    rec["sp"], rec["pk"] = scoring_and_key_plays(summ(), g.away, g.home, (rec["as"], rec["hs"]))
                    rec["dv"], rec["dr"] = drive_detail(summ(), g.away, g.home, (rec["as"], rec["hs"]), True, rec["id"])
                    if pbp is not None:
                        rec["dr"] = check_with_nflverse(rec["dr"], pbp.game(season, nv_week, g.away, g.home))
        elif rec["st"] == "in":
            if not rec["last"]:
                rec["last"], rec["lk"] = last_play_from_summary(summ(), False)
            # Biggest swing so far: the same key plays as a final game, checked against the
            # current score; if the play-by-play lags the score, keep the last run's list.
            if rec["as"] is not None and rec["hs"] is not None:
                _, pk = scoring_and_key_plays(summ(), g.away, g.home, (rec["as"], rec["hs"]))
                rec["pk"] = pk if pk is not None else (old.get("pk") if old.get("st") == "in" else None)
                dv, dr = drive_detail(summ(), g.away, g.home, (rec["as"], rec["hs"]), False, rec["id"])
                if dv is None and old.get("st") == "in":
                    dv, dr = old.get("dv"), old.get("dr")
                rec["dv"], rec["dr"] = dv, dr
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
