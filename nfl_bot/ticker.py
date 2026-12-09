"""Build the update bar (ticker.json + index.html) from verified data only."""
from __future__ import annotations

import html
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import Config
from .models import FINAL, IN_PROGRESS, OUT_STATUSES, POSITIONS, SCHEDULED, WATCH_STATUSES
from .storage import Store
from .teams import TEAMS

ET = ZoneInfo("America/New_York")


def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


def _et(iso: str) -> str:
    d = _dt(iso).astimezone(ET)
    return d.strftime("%a %b %-d, %-I:%M %p ET")


def _opp(g, team):
    return g["away"] if g["home"] == team else g["home"]


def _vs(g, team):
    return f"vs {g['away']}" if g["home"] == team else f"@ {g['home']}"


def _move(rank, prev):
    if not prev:
        return "new"
    return f"▲{prev - rank}" if prev > rank else f"▼{rank - prev}" if prev < rank else "–"


# Per team, at most this many "will miss" and "questionable" items (skill positions first).
INJURY_CAP = 3
_POS_ORDER = {p: i for i, p in enumerate(("QB", "RB", "WR", "TE", "K"))}


def build_items(store: Store, cfg: Config, season: int, now: datetime | None = None,
                teams: set[str] | None = None) -> list[dict]:
    """Verified update-bar items for `teams` (default: every covered team).

    Each item carries "teams": the team codes it is about, so the website can
    show one team's items more often.
    """
    now = now or datetime.now(timezone.utc)
    teams = set(teams or cfg.covered)
    games = [g for g in store.games(season) if g["home"] in teams or g["away"] in teams]
    items = []

    def add(kind, text, row, about):
        items.append({"type": kind, "text": text, "teams": sorted(t for t in about if t in teams),
                      "verified_by": row["sources"].split(","), "verified_at": row["verified_at"]})

    # Scores: live games, plus finals from the last 4 days
    for g in games:
        both = (g["away"], g["home"])
        if g["status"] == IN_PROGRESS:
            add("score", f"LIVE {g['away']} {g['away_score']} – {g['home']} {g['home_score']}"
                         + (f" ({g['detail']})" if g["detail"] else ""), g, both)
        elif g["status"] == FINAL and now - _dt(g["kickoff"]) <= timedelta(days=4):
            add("score", f"FINAL {g['away']} {g['away_score']} – {g['home']} {g['home_score']}", g, both)

    # Upcoming games
    upcoming = [g for g in games if g["status"] == SCHEDULED
                and now <= _dt(g["kickoff"]) <= now + timedelta(days=cfg.upcoming_days)]
    next_game = {}  # the game an injured player misses: a live one, else the next scheduled
    for g in sorted(games, key=lambda g: g["kickoff"]):
        if g["status"] in (IN_PROGRESS, SCHEDULED) and _dt(g["kickoff"]) >= now - timedelta(hours=5):
            for t in (g["home"], g["away"]):
                if t in teams and t not in next_game:
                    next_game[t] = g
    for g in upcoming:
        add("upcoming", f"Week {g['week']}: {g['away']} @ {g['home']} — {_et(g['kickoff'])}", g,
            (g["away"], g["home"]))

    # Injuries / players who will miss the next game (a few per team, skill positions first)
    count: dict[tuple, int] = {}
    injuries = sorted(store.injuries(teams), key=lambda i: (i["team"], _POS_ORDER.get(i["position"], 9), i["player"]))
    for i in injuries:
        who = f"{i['player']} ({i['position']}, {i['team']})" if i["position"] else f"{i['player']} ({i['team']})"
        why = f" – {i['detail']}" if i["detail"] else ""
        g = next_game.get(i["team"])
        kind = "missing" if i["status"] in OUT_STATUSES else "injury" if i["status"] in WATCH_STATUSES else None
        if not kind:
            continue
        n = count.get((i["team"], kind), 0)
        if n >= INJURY_CAP and i["team"] not in cfg.teams:
            continue
        count[(i["team"], kind)] = n + 1
        if kind == "missing":
            when = f" Week {g['week']} {_vs(g, i['team'])}" if g else " next game"
            add("missing", f"WILL MISS{when}: {who}, {i['status']}{why}", i, (i["team"],))
        else:
            add("injury", f"{i['status'].upper()}: {who}{why}", i, (i["team"],))

    # Rankings (latest week)
    wk = store.latest_ranked_week(season)
    if wk:
        for r in store.team_rankings(season, wk):
            if r["team"] in teams:
                items.append({"type": "ranking", "teams": [r["team"]],
                              "verified_by": ["computed from verified results"], "verified_at": "", "text":
                              f"POWER RANK (Wk {wk}): {TEAMS[r['team']]} #{r['rank']} "
                              f"({r['wins']}-{r['losses']}{'-' + str(r['ties']) if r['ties'] else ''}) "
                              f"{_move(r['rank'], r['prev_rank'])}"})
    pwk = store.latest_ranked_week(season, "player_rankings")
    if pwk:
        top: dict[str, int] = {}
        for r in store.player_rankings(season, pwk, "ALL"):
            if r["team"] not in teams or top.get(r["team"], 0) >= (3 if r["team"] in cfg.teams else 2):
                continue
            top[r["team"]] = top.get(r["team"], 0) + 1
            items.append({"type": "ranking", "teams": [r["team"]],
                          "verified_by": ["computed from verified stats"], "verified_at": "",
                          "text": f"TOP PLAYER #{r['rank']} (Wk {pwk}): {r['player']} ({r['position']}, {r['team']}) "
                                  f"{r['points']:.1f} pts"})
    return mix(items)


def team_feeds(items: list[dict], teams) -> dict[str, list[dict]]:
    """One mixed feed per team: every item about that team."""
    return {t: mix([i for i in items if t in i["teams"]]) for t in sorted(teams)}


MIX_ORDER = ("score", "missing", "injury", "ranking", "upcoming")


def mix(items: list[dict]) -> list[dict]:
    """Alternate item types (score, missing, questionable, ranking, upcoming, repeat)."""
    queues = {t: [i for i in items if i["type"] == t] for t in MIX_ORDER}
    out = []
    while any(queues.values()):
        for t in MIX_ORDER:
            if queues[t]:
                out.append(queues[t].pop(0))
    return out


def write_outputs(store: Store, cfg: Config, season: int, now: datetime | None = None,
                  banner: str = "") -> Path:
    cfg.output_dir.mkdir(parents=True, exist_ok=True)
    items = build_items(store, cfg, season, now, cfg.teams)
    held = [h for h in store.held() if any(t in h["key"] for t in cfg.teams)]
    feed = {"generated_at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "teams": sorted(cfg.teams), "items": items, "held_count": len(held)}
    (cfg.output_dir / "ticker.json").write_text(json.dumps(feed, indent=2))
    page = cfg.output_dir / "index.html"
    page.write_text(_render(store, cfg, season, feed, held, banner))
    return page


# ----------------------------------------------------------------------------- HTML
def _render(store, cfg, season, feed, held, banner) -> str:
    e = html.escape
    chips = "".join(
        f'<span class="item {it["type"]}"><b>{e(it["type"].upper())}</b> {e(it["text"])}'
        f'<i title="Confirmed by">✔ {e(" + ".join(it["verified_by"]))}</i></span>'
        for it in feed["items"]) or '<span class="item">No verified updates yet</span>'

    wk = store.latest_ranked_week(season)
    team_rows = ""
    for r in (store.team_rankings(season, wk) if wk else []):
        cls = ' class="mine"' if r["team"] in cfg.teams else ""
        team_rows += (f"<tr{cls}><td>{r['rank']}</td><td>{e(TEAMS[r['team']])}</td>"
                      f"<td>{r['wins']}-{r['losses']}{'-' + str(r['ties']) if r['ties'] else ''}</td>"
                      f"<td>{r['pf'] - r['pa']:+d}</td><td>{r['score']:.1f}</td>"
                      f"<td>{_move(r['rank'], r['prev_rank'])}</td></tr>")

    pwk = store.latest_ranked_week(season, "player_rankings")
    player_tables = ""
    for scope in ("ALL", *POSITIONS):
        rows = [r for r in (store.player_rankings(season, pwk, scope) if pwk else [])
                if r["team"] in cfg.teams]
        if not rows:
            continue
        body = "".join(f"<tr><td>{r['rank']}</td><td>{e(r['player'])}</td><td>{r['position']}</td>"
                       f"<td>{r['points']:.1f}</td><td>{r['season_points']:.1f}</td>"
                       f"<td>{_move(r['rank'], r['prev_rank'])}</td></tr>" for r in rows[:10])
        player_tables += (f"<div class='card'><h3>{'Overall' if scope == 'ALL' else scope}</h3><table>"
                          f"<tr><th>#</th><th>Player</th><th>Pos</th><th>Wk pts</th><th>Season</th>"
                          f"<th>Move</th></tr>{body}</table></div>")

    held_rows = "".join(
        f"<tr><td>{e(h['kind'])}</td><td>{e(h['key'])}</td><td>{e(h['status'].replace('_', ' '))}</td>"
        f"<td><code>{e(h['diffs'])}</code></td></tr>" for h in held)
    team_names = ", ".join(TEAMS[t] for t in sorted(cfg.teams))
    banner_html = f"<div class='banner'>{e(banner)}</div>" if banner else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta http-equiv="refresh" content="60">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>NFL Update Bar – {e(team_names)}</title>
<style>
:root {{ --navy:#0B162A; --orange:#C83803; --bg:#f4f5f7; --ink:#1b1f27; --muted:#5d6675; }}
* {{ box-sizing:border-box }}
body {{ margin:0; font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--ink) }}
.bar {{ position:sticky; top:0; background:var(--navy); color:#fff; overflow:hidden; white-space:nowrap;
       border-bottom:4px solid var(--orange); z-index:2 }}
.track {{ display:inline-block; padding:12px 0; animation:scroll {max(30, 9 * len(feed['items']))}s linear infinite }}
.bar:hover .track {{ animation-play-state:paused }}
@keyframes scroll {{ from {{ transform:translateX(0) }} to {{ transform:translateX(-50%) }} }}
.item {{ margin:0 28px; }}
.item b {{ font-size:11px; letter-spacing:.06em; padding:2px 6px; border-radius:3px; margin-right:6px; background:#36435c }}
.item i {{ font-style:normal; font-size:11px; color:#9fb0cc; margin-left:8px }}
.score b {{ background:#1e8e3e }} .missing b {{ background:#c5221f }} .injury b {{ background:#e37400 }}
.upcoming b {{ background:#1a73e8 }} .ranking b {{ background:var(--orange) }}
.banner {{ background:#fff4e5; color:#7a4100; padding:8px 20px; font-size:13px; border-bottom:1px solid #f0d9b5 }}
main {{ max-width:1100px; margin:0 auto; padding:24px 20px 48px }}
h1 {{ margin:0 0 4px; font-size:24px }} h2 {{ margin:32px 0 10px; font-size:18px }} h3 {{ margin:0 0 8px; font-size:15px }}
.sub {{ color:var(--muted); margin:0 0 8px }}
.grid {{ display:grid; grid-template-columns:repeat(auto-fill,minmax(320px,1fr)); gap:16px }}
.card {{ background:#fff; border-radius:8px; padding:14px 16px; box-shadow:0 1px 2px rgba(0,0,0,.08) }}
table {{ border-collapse:collapse; width:100%; font-size:14px; font-variant-numeric:tabular-nums }}
th, td {{ text-align:left; padding:5px 8px; border-bottom:1px solid #eceef1 }}
th {{ color:var(--muted); font-weight:600; font-size:12px }}
tr.mine td {{ background:#fdeee7; font-weight:600 }}
code {{ font-size:12px; color:#6b3b00 }}
</style></head><body>
<div class="bar" aria-label="Update bar"><div class="track">{chips}{chips}</div></div>
{banner_html}
<main>
<h1>{e(team_names)} — Update Bar</h1>
<p class="sub">Every item above was confirmed by two independent sources before it was posted.
Updated {e(feed['generated_at'])}. {len(held)} item(s) waiting for a second-source match.</p>
<h2>Team power rankings{f' — through Week {wk}' if wk else ''}</h2>
<div class="card">{f'<table><tr><th>#</th><th>Team</th><th>Record</th><th>Pt diff</th><th>Score</th><th>Move</th></tr>{team_rows}</table>' if team_rows else '<p class="sub">No rankings yet. Run the weekly job.</p>'}</div>
<h2>Player rankings{f' — Week {pwk}' if pwk else ''}</h2>
<p class="sub">Half-PPR points from verified box scores. Ties broken by season total.</p>
<div class="grid">{player_tables or '<p class="sub">No player rankings yet.</p>'}</div>
<h2>Held back (not confirmed by both sources)</h2>
<div class="card">{f'<table><tr><th>Kind</th><th>Item</th><th>Reason</th><th>Details</th></tr>{held_rows}</table>' if held_rows else '<p class="sub">Nothing held. All checked data matched.</p>'}</div>
</main></body></html>"""
