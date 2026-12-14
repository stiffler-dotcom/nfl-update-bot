# NFL Update Bot (starting with the Chicago Bears)

A bot that checks NFL data every day, ranks teams and players every week, and
publishes an **update bar** with upcoming games, injuries, players who will
miss the game, and score updates.

Pure Python 3.10+ standard library. No packages to install.

## The "two-factor" check

Nothing reaches the update bar unless **two independent sources report the same
thing**.

### Source ranking

| Rank | Sources |
|---|---|
| Primary | the official club sites (all 32 teams' own websites) |
| Secondary | ESPN (its game data carries the DraftKings betting lines). DraftKings' own feed refuses automated cloud requests, so it isn't read directly. |
| Tertiary | TheSportsDB, Sleeper, nflverse (play-by-play from the NFL's own stats feed) |

Sources are asked in that order, and when several agree the highest-ranked one's
record is published. When a club site reports an item, two lower-ranked sources
can't outvote it: if no other source agrees with the club, the item is **held**.
When the club site is silent on something (a live game, a postseason game, a stat
line), the remaining sources still need two in agreement.

| Data | Sources (rank order) | Must match |
|---|---|---|
| Schedule and final scores | official club sites (`/schedule/`), ESPN, TheSportsDB (any 2 of 3, never against the club) | kickoff (±10 min), status, both scores |
| Live in-game scores | ESPN, TheSportsDB (club pages fill live scores by script, so they aren't read) | both scores |
| Playoff seeds and clinches | ESPN standings, the bot's own standings from verified games | record, seed; clinch marks to the level both confirm |
| Injuries / out players | official club sites (all 32), ESPN, Sleeper (any 2 of 3, never against the club) | player, team, injury status |
| Player stats (rankings + fantasy points) | ESPN box scores, Sleeper | every stat field, exactly |
| Kicker and D/ST stats | ESPN box scores + scoring plays, Sleeper | FG made by distance (0-39, 40-49, 50+), FG/XP misses; sacks, INTs, fumble recoveries, defensive/return TDs, safeties, yards allowed |

The official club schedule pages (each team's `/schedule/`, all 32 clubs on one
shared platform and parser) give every regular-season game's kickoff and final
score; each page holds the club's whole season, so the 32 pages are read once
and reused for 10 minutes. A game whose time is still TBD is left out until the
club posts it. The official club injury reports (each team's `/team/injury-report`
page) add the teams' own game designations and practice participation. One club page lists both teams of a
game, so the bot skips clubs it has already seen. The hosts are allowed in the
`nfl-update-bot` cloud environment.

Kickers and defenses use ESPN standard scoring: FG 0-39 yd 3, 40-49 yd 4, 50+ 5,
missed FG -1, XP 1, missed XP -1; D/ST sack 1, INT 2, fumble recovery 2, TD 6,
safety 2, plus points-allowed tiers (0 = +5 ... 46+ = -5, from the verified
final score) and yards-allowed tiers (under 100 = +5 ... 550+ = -7).

Anything that disagrees, or appears in only one source, is **held**. It is
logged, shown in the "Held back" table, and checked again on the next run. If a
source is down, the bot keeps the last verified data and doesn't publish from
one source alone. Rankings are computed only from verified results and stats.

## Quick start

```bash
python3 -m nfl_bot demo      # offline sample run -> output/demo/index.html
python3 -m nfl_bot daily     # live: games, scores, injuries -> output/index.html
python3 -m nfl_bot weekly    # live: verify stats, compute team + player rankings
python3 -m nfl_bot scores    # live: refresh scores only
python3 -m nfl_bot status    # list held items and why
python3 -m nfl_bot run       # keep running on the built-in schedule
python3 -m unittest discover -s tests
```

Open `output/index.html` in a browser (it refreshes every 60 s), or read
`output/ticker.json` to feed another display.

## Website (NFL Matchup Lab)

The site can't call outside APIs, so the bot pushes verified data into the
site's shared database:

| Document | Contents |
|---|---|
| `site/week` | the front page (This Week): every game of the current week with kickoff, network, helmets with verified records, live score, clock, possession, down and distance, and the latest play (see below) |
| `ticker/{TEAM}` | update bar items about one team, each with the sources that confirmed it |
| `site/rk-NFC`, `site/rk-AFC` | player rankings for each conference (per team and per division) |
| `prefs/{uid}` | a visitor's favorite team and saved trade-analyzer setup (written by the page) |
| `adreq/{uid}` | a visitor's ad-space request: business, contact name, email, optional phone (written by the page; only the owner can read them all) |
| `site/fp-QB`, `site/fp-RB`, `site/fp-WR`, `site/fp-TE`, `site/fp-K`, `site/fp-DST` | the Fantasy Trade Lab player pool: each player's verified half-PPR points and catches for every week, and his confirmed injury status |
| `site/fp-meta` | rest-of-season schedule (weeks through 17) and each defense's points allowed to every position, as a matchup factor from 0.8 to 1.2 |
| `site/rankings` | team power rankings; per ranked division: standings, rank history and player rankings (`divisions`, `history`, `players`) |
| `site/ad`, `site/adfoot` | top and bottom ad bands, edited on the page by the owner (headline, line, https link, button, on/off) |
| `site/state` | current fantasy week and when its lineups lock (first kickoff) |
| `weeks/w<N>` | verified fantasy points for every player that week |
| `site/playoffs` | playoff seeds 1-7 per conference with records and confirmed clinch marks, teams still in the hunt, and once the field is set the bracket with every verified playoff result |
| `brackets/{uid}` | a visitor's three brackets (`b`: picks, the field they were made on and a Super Bowl total-points tiebreaker each), written by the page; everyone can read them for the standings |
| `site/brk-lock` | every bracket as it stood at the first Wild Card kickoff; the standings score this copy |

### Fantasy Trade Lab

The Fantasy page is not a league of its own: it's a trade analyzer for ESPN
leagues. Visitors paste their ESPN roster (and, optionally, other teams'
rosters), pick their scoring (PPR, half PPR or standard) and league size, then
build a mock trade.

Importing: the page offers an "Import ESPN league" bookmark (source in
`site/espn_import.js`, embedded minified in the page). Clicked on any page of
an ESPN fantasy league while signed in to ESPN, it reads the league from ESPN's
league API with the visitor's own ESPN sign-in and shows one code to copy. Pasting
that code into the Fantasy page fills in the visitor's roster (matched by the
team page they were on, or their ESPN sign-in), every other team, the scoring
and the league size; a picker lets them change which team is theirs. The site
itself never contacts ESPN. Pasting a roster copied from an ESPN page still
works: player names are matched against the verified player pool.

The page shows:

* **Fairness:** each side's rest-of-season points over a replacement player,
  with extra pieces in a 2-for-1 counting less, and a verdict.
* **Lineup change:** how the trade changes each team's best weekly lineup
  (QB, 2 RB, 2 WR, TE, FLEX, K, D/ST) through week 17.
* **Better options:** players at the same trade value who help more, and fair
  1-for-1 deals with every added team, those that help both lineups first.

Projections: half last-four-games average plus half season average, scaled by
each remaining opponent's matchup factor, with byes and confirmed injury
statuses applied. Only stat lines confirmed by two sources are used. A late
season game whose two sources agree on the matchup but not yet on the kickoff
time (flex scheduling) still counts for the schedule.

### Playoff bracket

The Playoffs page shows the official bracket and a bracket challenge.

* **Official bracket:** until the regular season ends it shows the field "if
  the season ended today". Seeds and records are shown only where two
  independent views agree: the bot's own standings, computed from games ESPN
  and TheSportsDB both confirmed with the NFL's tiebreaking steps (head to
  head, division, common games, conference, strength of victory and of
  schedule), and ESPN's standings. A seed they disagree on shows both teams as
  tied until they match. Clinch marks (#1 seed, division, playoff spot,
  eliminated) appear when ESPN's mark and the bot's own math both confirm
  them. The math ignores tiebreakers, so it can lag ESPN until the last week.
  Once week 18 is final the field is set, and playoff games (stored as weeks
  19 Wild Card, 20 Divisional, 21 Conference, 23 Super Bowl, from ESPN and
  TheSportsDB) fill in as they finish. After the Wild Card round the #1 seed
  plays the lowest seed left.
* **Update bar:** on the Playoffs tab the scrolling bar shows only the
  playoff race: projected Wild Card matchups, #1 seeds, confirmed clinches and
  eliminations, seed changes since last week (the playoffs doc keeps the
  previous week's seeds in `prev`), the first teams out, and in January every
  playoff game's kickoff, live score and result. Between those it shows
  verified updates (scores, injuries, next games) for teams in the field
  only, at most three per team. The other tabs keep the league-wide bar.
* **Bracket challenge:** visitors fill in up to three brackets, switching
  between them with the arrows at the bottom of the section. Each one picks a
  winner for every game with the same reseeding, plus a Super Bowl
  total-points tiebreaker. Every bracket with picks gets its own row in the
  standings. Picks save to
  `brackets/{uid}` and can change until the first Wild Card kickoff. The first
  sync after that kickoff copies every bracket into `site/brk-lock` (keyed `<uid>:<1-3>`), and the
  standings score that copy, so later edits never count. Points per correct
  pick: Wild Card 1, Divisional 2, Conference 4, Super Bowl 8. A bracket filled
  in before the field is final is flagged if the field changes, with a button
  to update it.

`site/state`, `weeks/w<N>`, `league/config`, `teams/<id>` and `picks/p###` are
from the earlier league version of the page; the bot still keeps `site/state`
and `weeks/w<N>` up to date, but the page no longer reads them.

### This Week (front page)

The site opens on This Week: every game of the current week grouped by
day and listed in kickoff order, each shown with the two teams' helmets and names. Once a game starts,
the score appears under each helmet, with the clock, who has the ball and the
down and distance. Live games are outlined in green. The front stays simple: the
score, the win-chance bar and the situation.

**Flip for drives.** Tapping a started game (or its "Drives" button) turns the
card over. The back shows:

- while live, the **current drive** play by play: down and distance, the play,
  and the yards gained, with the latest play marked;
- once final, the **go-ahead drive**: the winner's drive that put them ahead for good;
- the biggest swing so far (live) or the play of the game (final);
- **drive by drive** (collapsed): start time and spot, plays, net yards, time, result;
- the scoring plays (finals, collapsed).

Play-by-play is ESPN's (`dv`, `dr` in `site/week`) and is used only when its
running score ends at the verified final (or the current live score). A play's
yards are shown only when ESPN's three numbers agree: the stat field, the
yardage in the play text, and the change in field position (when the same team
keeps the ball and there's no penalty); otherwise the page shows a dash. Kicks
show no number and plays wiped out by a penalty show "PEN". A drive's net yards
are checked against its start and end spots the same way.

**Second check from nflverse.** nflverse publishes every play of the season,
built from the NFL's own game-stats feed (GSIS), as one file per season on
GitHub (about 13 MB, cached for 3 hours). It updates after games, about once a
day, so it checks final games. ESPN's play ids end with the NFL's play id, so the
two line up play for play. Once nflverse has a final game, the go-ahead drive is
checked again: a play's yards stay only if nflverse has the same number (a play
ESPN contradicted itself on is shown when nflverse matches the yards in ESPN's
play text), and the card says "yards checked with NFL play-by-play".
Interceptions and lost fumbles show "INT" / "FUM" instead of a yardage, because
their text carries the return, not a gain. In Week 13, 1,647 of 1,650 plays
with an ESPN yardage matched nflverse; the other 3 show a dash. Live drive detail is
as fresh as the last sync (about hourly on game days).

Each game also shows each team's chance to win as a bar in team colors, from
the site's own model: the same formula the Matchups tab uses (team ratings from
point margin and the last four games, head-to-head, 2.5 points of home field and
the QB/RB-versus-defense edge, turned into a chance with a logistic curve). A
game therefore shows the same pre-kickoff number on both pages. Once it starts,
the live number applies the same curve to the home lead plus the share of the
pre-game spread still to play, with the curve tightening as time runs out; the
ball is worth 1 point (3 in the red zone). The bot sends the seconds left
(`rem`) with each live game. Started and final games show the live (or final)
number, with the pre-kickoff split for both teams under the bar and marked on it.
A **Kickoff** button under the bar (next to Q2/Q3/Q4 on finals) switches that
card to the pre-kickoff chances on the bar itself; while the game is live the
current number shows underneath. Tapping it again goes back.

**Playoff chances (back of the card).** Turning a started game over shows each
team's chance to make the playoffs near the top of the back, as a bar in team
colors. The bot plays out the rest of the regular season 2,000 times
(`playoffs.odds`, stored as `odds` in `site/playoffs`): each remaining game's
winner is drawn from the two teams' point differential per game (pulled toward
average as if 3 average games had been played), 1.5 points of home field and a
13-point spread, and each simulated season is seeded with the same tiebreakers
as the playoff picture. Only verified final games count. The numbers are a
model, not a verified fact, so "Clinched" (100) and "Eliminated" (0) appear only
when the strict clinch math settles it; otherwise the page shows >99% or <1%.
The random seed is fixed per season and week, so the numbers hold steady between
hourly runs until a game finishes. Once the regular season is over the odds are
dropped.

Kickoff times and final scores follow the two-source rule. Live scores and play
text come from ESPN while a game is on (TheSportsDB's free feed has no in-game
data), so the page marks them "ESPN live" until a second source matches; a
final score shows "2 sources" once both agree. If either source fails to
answer, nothing is written.

During game windows a separate scheduled job runs only the front page:

1. Query the `site` collection where `doc` is `"week"` (just `site/week`), saving the result to a file.
2. `python3 -m nfl_bot live --query site=<file> --out ops.json`
3. Apply the write in `ops.json` (none when nothing changed).

### Sync procedure (what the scheduled job does)

Site: NFL Matchup Lab, artifact `4ff953d7-9d3c-450f-9f54-1b7df38ce59e`.

1. Query the site database's `site`, `weeks`, `ticker` and `brackets`
   collections, saving each result to a file (one JSON object per line with
   id, data, version; an empty file for an empty collection).
2. `python3 -m nfl_bot sync --query site=<site file> --query weeks=<weeks file> --query ticker=<ticker file> --query brackets=<brackets file> --out ops.json`
3. Apply the writes in `ops.json` to the site database (at most 50 per call).
   Each write of an existing document carries `ifVersion`; if one is refused
   because the document changed, start again from step 1 once.

Unchanged documents are skipped, finished weeks are never rewritten, and points
already written are never changed.

Each final game has a **Q2 Q3 Q4** row. Picking a quarter changes only the win bar
and its two numbers to the chance at the start of that quarter: the same model as the
live number (the score when the quarter began and the time left, no possession). There's
no Q1 button: the start of Q1 is kickoff, and the kickoff split for both teams always
stays under the bar. Picking the same quarter again goes
back to the final view. The quarter scores come from ESPN's line score and are kept only
when they add up to the final score that the official club site and the other sources
verified; otherwise the row isn't shown.

Each final game also shows:

- **Play of the game** (in place of the last score): of every scoring play and turnover
  (interception, lost fumble, turnover on downs, missed or blocked kick), the one that
  moved the winner's chance the most, rated with the site's own model from the score,
  time left, and who had the ball (inside the 20 counts as red zone) just before and
  just after the play. The card shows the winner's chance before and after it.
- While a game is on, the same rating runs on the plays so far and the card shows the
  **biggest swing so far** (either team) under the latest play, refreshed with each live
  update; it's checked against the current score, and if the play-by-play lags the
  score the previous update's pick stays.
- **Scoring plays**, collapsed under the card: quarter, clock, team, the play with the
  scorer in bold, and the score after it.

Both come from ESPN's game summary (the club sites don't publish play-by-play), fetched
once per final game and kept. They're used only when the scoring plays step up, never
down, to exactly the verified final score; otherwise the card falls back to the last score.

## Schedule

Recommended (times ET):

| When | Job | Why |
|---|---|---|
| Daily 9:00 AM | `sync` | games, injuries, update bar |
| Wednesday 5:00 PM | `sync` | official club injury reports are posted by ~4 PM; the previous week locks and the counter resets |
| Thursday, Sunday and Monday nights, after games | `sync` | final scores and fantasy points |
| During games (Thu, Sat, Sun, Mon and holiday slates) | `live` | front-page scores and latest play |

`python3 -m nfl_bot run` keeps a local copy running on the same timetable and
writes the stand-alone update bar to `output/index.html`.

## Rankings

* **Team power rankings** (all 32 teams, so the Bears' rank means something):
  45% win %, 25% point differential, 15% strength of schedule, 15% last-3-games form.
  Shows movement from the previous week.
* **Player rankings** (Bears QB/RB/WR/TE): half-PPR fantasy points for the week,
  overall and by position, with season totals and movement.

## Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `NFL_BOT_TEAMS` | `CHI` | Teams the update bar follows, comma-separated |
| `NFL_BOT_RANK_DIVISIONS` | `ALL` (all eight) | Divisions on the Rankings tab: standings by power rank, rank history, per-team top 10 and a combined division top 15 |
| `NFL_BOT_TICKER_TEAMS` | `ALL` | Teams with an update-bar feed (`ticker/{TEAM}`); each visitor's favorite team is shown every other item |
| `NFL_BOT_RANK_TEAMS` | (none) | Extra single teams to rank besides those divisions |
| `NFL_BOT_DATA` | `data` | SQLite database and caches |
| `NFL_BOT_OUTPUT` | `output` | Update bar output |
| `SPORTSDB_API_KEY` | `123` | TheSportsDB key (free key by default) |

## Layout

```
nfl_bot/
  sources/official.py   primary: club sites (schedule, finals, injuries)
  sources/espn.py, sportsdb.py, sleeper.py   secondary / tertiary adapters
  verify.py      two-source verification gate
  storage.py     SQLite (verified data, held items, rankings)
  rankings.py    team power + player rankings
  ticker.py      update bar (ticker.json + index.html)
  live.py        front page: this week's schedule, live scores, latest play
  bot.py         jobs, scheduler, CLI
  demo.py        offline sample data with planted disagreements
```

## Notes

* ESPN, Sleeper and TheSportsDB endpoints are free and unofficial, and they can
  change. Parsers are covered by tests built from their response formats. Run
  `daily` once on a networked machine to confirm.
* The free TheSportsDB key is rate-limited and may lag on live scores. When it
  lags, live scores are held until both sources agree. A paid key
  (`SPORTSDB_API_KEY`) updates faster.
