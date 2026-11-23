# Workload Shadow Collection

The first non-WNBA markets are NFL Passing Yards, NCAAF Rushing Yards,
MLB Pitcher Strikeouts, and NHL Shots on Goal. Each sport has its own
versioned shadow cohort. No recommendation, paid release, or entry is created.

Run from the repository with the desktop Python environment:

```sh
venv/bin/python -m scripts.collect_stat_shadow NFL
venv/bin/python -m scripts.collect_stat_shadow NFL --apply
venv/bin/python -m scripts.collect_stat_shadow NFL --settle
venv/bin/python -m scripts.collect_stat_shadow NFL --report
```

The default previews the archived board and never queues forecasts. Capture
requires a fresh, same-day standard offer ahead of game start and a forecast
backed by verified history, rather than a market prior. Settlement checks
stored final stats after the correction window; a player, matchup, or date
mismatch remains unresolved. The command does not refresh providers.

The read-only report separates model versions and counts pending, settled,
excluded, and duplicate decisions. Probability metrics remain unavailable
until at least 30 distinct player-games across five Eastern game dates have
verified exact-line outcomes. The Brier comparison against 50% is descriptive
and does not qualify a model for paid use.

This is a manual rollout. Next, verify live settlement coverage by league
before enabling automatic capture.
