# SimLab progress

Development branch: `codex/edgeiq-simlab`. Existing worktree changes preserved.
Milestone 0 artifacts are in the SimLab architecture, audit and roadmap docs.
Baseline: `.ci-venv/bin/pytest -o addopts='' -q` reported 1,582 passed and
2 skipped. The three new SimLab tests passed separately.

Milestone 1 started: empirical bootstrap and normal draws, seeded replay,
exact-line over/under/push probabilities, quantiles, sampling error, and
bounded batch callbacks for cancellation and progress. No production wiring.

Run persistence and API are implemented on the development branch:
`POST /api/simlab/runs` queues validated inputs, `GET /api/jobs/{job_id}`
reports progress, and `GET /api/simlab/runs/{run_id}` returns completed research
runs. Apply `alembic upgrade head` against the intended development database
before running the API. No live migration was run.

NBA count-model foundation started: empirical and Poisson baselines for points,
rebounds and assists, using up to 15 verified prior games and requiring at least
five. Timestamp/identity checks run before fitting; conflicting game rows are
excluded. The point-in-time adapter accepts observations from a caller; live
league ledger retrieval and chronological evaluation are not wired yet.

Chronological evaluator compares empirical and Poisson Over/Under/Push
probabilities using multiclass Brier score and log loss. It excludes late
observations and reports insufficient history, duplicate targets, and
conflicting finals. Existing final-stat import timestamps are not a verified
immutable record of when a given value first became available.

Opt-in prospective evidence exports are available via
`python -m scripts.capture_simlab_nba --final-date YYYY-MM-DD --output PATH`
or `--offer-id SNAPSHOT_ID --output PATH`. The collector does not change the
ledger or overwrite an artifact. The capture timestamp is the availability
bound, even when exporting a past game.

Use `python -m scripts.capture_simlab_nba --pregame --output PATH` to discover
fresh pregame NBA count-stat offers from the existing cache without supplying
snapshot IDs. The default batch limit is 300. Discovery does not refresh
providers or establish ESPN identity; offers still need that mapping before
they can be used for validation.
Add `--diverse` to prefer standard lines, keep one line per provider/player/
event/stat, and alternate across the supported markets available in the cache.

Live ESPN capture for December 2, 2026 returned 687 usable NBA count-stat
records. A bounded check of 300 recent NBA offer snapshots found no eligible
fresh pregame rows at check time. Exact identity matching now requires an
explicit sportsbook-to-ESPN player link and a unique matching NBA game and
start time. That gate is fixture-tested, not verified on a live matched offer.

First live cohort scored December 5, 2026: 30 frozen PrizePicks offers
matched to ESPN event 401909451 (Spurs at Mavericks). Ten distinct NBA
points forecasts scored against the verified final; 19 repeated
player/game/market offers and one thin-history forecast were excluded.
Empirical Brier/log loss: 0.2301/3.5386. Poisson: 0.2101/1.1357.
This validates the research workflow for one game, not model superiority
or promotion. Next: capture a diverse cohort across multiple games and markets.

The second cohort captured 90 distinct standard-line offers across eight NBA
games, verified 58 player links, and scored 80 forecasts. Seven were excluded
for thin prior history and three for missing or conflicting finals. Using
equal game weights, empirical led Brier for assists and points, Poisson led
for rebounds, and smoothed empirical led points log loss. The small cohort
does not justify model promotion. No minutes model was scored on this cohort:
the earlier pregame history did not contain minutes.

The first research screen is linked from Research and served at
`/static/simlab.html`. It queues reproducible simulation runs and reads
versioned NBA score reports locally in the browser. The API requires the
SimLab Alembic migration on the target database; it was verified over HTTP
with a migrated, isolated SQLite database. Desktop and hosted production
were not migrated as part of this verification.

Resolve a frozen batch offline with
`python -m scripts.match_simlab_nba --offers OFFERS.json --player-links LINKS.json --schedule GAMES.json --output MATCHED.json`.
Supply a JSON array of verified links with `provider`, `provider_player_id`,
and `espn_player_id`, and a JSON array of ESPN NBA schedule rows from
`fetch_game_times`. The command creates a separate research artifact with
matched offers and unresolved snapshot IDs; it never overwrites the capture.
Alternatively, use `--fetch-schedule` instead of `--schedule GAMES.json`
to retrieve ESPN schedules for up to seven distinct Eastern slate dates.
Explicit verified player links are still required.
The matching artifact reports unresolved reasons per snapshot and in aggregate:
missing or ambiguous player links, incomplete offer schedules, and missing or
ambiguous exact schedule matches. Name-derived aliases alone are not verified
cross-provider links.
The `player_link_review` list groups identity problems by sportsbook and
player ID, with affected snapshots and matchups. It is a review queue, not a
verified link file; it does not infer or save cross-provider IDs.
New captures also carry the stored player lookup key for review context.
Older captures remain usable, and these keys never determine a match.

Score the matched batch offline with
`python -m scripts.score_simlab_nba --offers MATCHED.json --finals HISTORY.json --finals RESULTS.json --output REPORT.json`.
Repeat `--finals` for each frozen ESPN batch. Historical finals must have been
captured before the offer to qualify as model inputs; exporting older games
after the forecast does not backdate their availability.
Score reports retain SHA-256 fingerprints of the exact offer and finals files
used, including the order of the finals inputs.
Each scored forecast includes its offer snapshot, exact line, verified outcome,
prior-game count, and each baseline's over, under, and push probabilities.
Excluded forecasts also retain the snapshot ID and explicit exclusion reason.
Coverage reports distinct scored players and games per market, with outcome
counts. Multiple players in a single game are not evidence across many games.
Game-weighted scores average within each game before averaging across games.
They complement the per-offer scores and are not uncertainty intervals.
An opt-in `--include-smoothed` scoring comparison blends the empirical counts
with a fixed two-game Poisson prior. It uses only pre-forecast history, does
not replace either baseline, and is research-only.
New ESPN captures retain positive, unambiguous box-score minutes alongside
count stats. An NBA research baseline projects minutes from the latest five
eligible appearances and applies pooled per-minute production. It requires
five verified pairs. The score report compares it separately with a Poisson
baseline fitted on the same paired appearances and scored on the same offers.
This is playing-time adjustment, not a team-relative usage estimate.

For a prospective minutes comparison, run
`python -m scripts.validate_simlab_minutes freeze --input MATCHED.json --evidence HISTORY.json --output FORECASTS.json`
before tipoff. After settlement, run
`python -m scripts.validate_simlab_minutes score --input FORECASTS.json --evidence RESULTS.json --output SCORES.json`.
The scorer uses the saved probabilities verbatim; it does not load training
history or refit. Both commands record input hashes and refuse to overwrite.
Use `--comparison usage` on the freeze command for the points-only matched
usage comparison. The scorer recognizes the saved comparison automatically.
For the assists/rebounds follow-up, freeze each matched slate with
`--comparison half_minutes`. This applies exactly half of the full
minutes model's change to the paired Poisson mean, using the same history
and line. Do not regenerate forecasts after the game starts.

After games settle, run:

```sh
python -m scripts.capture_simlab_nba --frozen-forecasts FROZEN_A.json --frozen-forecasts FROZEN_B.json --output FINALS.json
python -m scripts.validate_simlab_minutes score --input FROZEN_A.json --input FROZEN_B.json --evidence FINALS.json --output SCORES.json
```

Use new output paths for partial or expanded results. Multi-cohort scoring
rejects mixed comparisons and overlapping player/game/stat forecasts and
reports the Eastern slate dates represented. These artifacts are research-only.
Prospective reports include game coverage and paired loss deltas
(challenger minus baseline; negative favors the challenger). They show both
per-offer and equal-game-weighted deltas, not a promotion decision.

### Prospective NBA exact-line market comparison

Use the matched NBA offers and pregame ESPN history from the same prospective
capture workflow. Once the regular app odds feed has cached paired prices for
those offers, export the cache and freeze the comparison before tipoff:

```sh
python -m scripts.capture_simlab_nba --cached-market-quotes MATCHED.json --output QUOTES.json
python -m scripts.validate_simlab_minutes freeze --comparison market --input MATCHED.json --evidence HISTORY.json --market-quotes QUOTES.json --output MARKET_FROZEN.json
```

The quote export makes no provider calls. At freeze time both the offer and
quotes must be within five minutes, the event and start must match, and a book
must have both prices for the same player, stat and half-point line. Whole
lines are skipped because their no-vig prices don't tell us the push
probability. Missing or stale quotes don't become 50/50 estimates. The file
retains the books, timestamps, input hashes, and paired forecasts: recent
15-game Poisson versus the median exact-line no-vig probability.

For a bounded live research pull, use
`python -m scripts.capture_simlab_nba_quotes --matched-offers MATCHED.json --output QUOTES.json`
in place of the cached export. It requests all three markets together once per
eligible game. A +10 minute Odds API schedule offset is accepted only when
the offer still agrees with a fresh pregame ESPN schedule and the odds index
identifies one event with the same ordered teams. Both start times are retained;
the earlier ESPN/offer time remains the deadline. Do not backfill forecasts.

When The Odds API is unavailable, pass `--feed sharpapi` to the same live
capture command. The bounded fallback reads up to four pages of NBA DraftKings
prices and requires the exact ESPN start and matchup. Each side needs a fresh
`price_updated_at` (a fresh response timestamp is insufficient). Missing pairs
or incomplete slate coverage remain excluded and do not affect paid entries.
The freeze report also breaks down market exclusions by stat, including stale
SharpAPI pairs and conflicting exact-line prices. A stale pair is not a missing
line: a later pregame capture may help, but only if both prices actually update
before the verified tipoff. Do not widen the five-minute window to grow samples.

After verified ESPN finals, use `--frozen-forecasts MARKET_FROZEN.json` to
capture them and the existing `score` command to compare the saved forecasts.
The report uses the same multiclass Brier convention as other SimLab reports
(for half-point lines, twice the usual binary Brier score), log loss, and
per-game weighted differences. This is a research baseline comparison, not a
production-model promotion or a paid-entry change.

### Prospective NBA opponent comparison

Capture ESPN history **before** capturing pregame offers, then match the
offers to ESPN IDs using the existing identity workflow. If the local
offer cache is empty, `python -m scripts.capture_simlab_nba --live-prizepicks --output OFFERS.json`
captures fresh standard NBA lines from PrizePicks without writing to the database.
Conflicting standard lines for the same player, game, and stat are excluded.
Freeze before tipoff:

```sh
python -m scripts.validate_simlab_minutes freeze --comparison matchup --input MATCHED.json --evidence HISTORY.json --output MATCHUP_FROZEN.json
python -m scripts.capture_simlab_nba --frozen-forecasts MATCHUP_FROZEN.json --output MATCHUP_FINALS.json
python -m scripts.validate_simlab_minutes score --input MATCHUP_FROZEN.json --evidence MATCHUP_FINALS.json --output MATCHUP_SCORES.json
```

Run the second and third commands after verified finals are available. Each
pair uses the same exact offer line and up to 15 prior verified player
games. The challenger blends the Poisson mean toward the player's recent
average against that opponent. It requires a pregame team from the sportsbook
board, at least five prior games overall and two unambiguous
opponent games within that window. Coverage and paired Brier/log-loss deltas
are reported separately for points, assists and rebounds. This tests
head-to-head history, not position defense, and does not change production
scoring. Older captures without opponent evidence are not backfilled.

The separate `--comparison extended_matchup` experiment keeps the same
15-game Poisson baseline and two-game minimum. Only its opponent sample can
look back 60 calendar days, and only verified regular-season games qualify.
Each opponent game's weight halves every 30 days. The sum of those weights
also controls shrinkage toward the baseline, so two old games have less
influence than two recent ones. Collect up to four 15-day history exports
before the offer capture and pass each as a separate `--evidence` file.
Score extended cohorts together, not mixed with the original matchup test.

New ESPN exports retain explicit player field-goal attempts, free-throw
attempts, and turnovers on played NBA count-stat rows when all three raw
box-score fields are valid. These inputs are not generated from settlement
defaults. When verified team totals and elapsed game minutes are available,
exports include an overtime-aware box-score usage estimate:
`100 * (player FGA + 0.44 * FTA + TO) / (team FGA + 0.44 * FTA + TO) * game minutes / player minutes`.
Incomplete or implausible inputs omit the estimate. It does not measure
actual on-court possessions. The research-only points challenger adjusts
the minutes model by the ratio of recent expected usage to historical
minutes-weighted usage. It requires five prior minutes-and-usage pairs.
Its Brier and log loss comparison uses the same training games and target
offers as a minutes-only baseline; it is not wired to recommendations.
Use `python -m scripts.capture_simlab_nba --matched-offers MATCHED.json --output RESULTS.json`
to capture only the
cohort's started ESPN events. Only completed games produce final records.

Prepare history before the next offer capture with
`python -m scripts.capture_simlab_nba --final-date YYYY-MM-DD --final-days 15 --output HISTORY.json`.
The optional window covers up to 15 Eastern calendar days, not 15 appearances
per player. Every row retains the actual capture time.

The selected-provider refresh job reports when the provider board is ready,
not when its background archive has finished writing offer snapshots.
For prospective validation, run the refresh before tipoff and capture only
after eligible snapshots are visible. An empty capture is not a scored cohort.
