# SimLab repository audit

| Area | Current foundation | SimLab decision |
| --- | --- | --- |
| Runtime | FastAPI routers/application services, vanilla JS desktop and responsive web shell, SQLAlchemy and Alembic | Add an isolated research boundary; no new frontend stack or datastore |
| Data | ESPN and optional league feeds; provider offer snapshots, final stats, and player identity repositories | Reuse canonical identities and timestamped inputs; never infer missing outcomes |
| NBA/NFL | Probabilistic player forecasts, team game features, NBA validation and position evidence; NFL data adapters | Start with NBA; possession and drive models are not yet implemented |
| Markets | PrizePicks and Underdog adapters, line history, freshness and settlement controls | Keep simulated probability distinct from a verified offer or payout |
| Risk | Existing correlation, card analysis, bankroll controls, and Kelly shadow diagnostics | No changes to paid release or sizing gates |
| Assistants | Local Ollama, LM Studio client, copilot services | Explain stored evidence; do not generate authoritative statistical inputs |
| Operations | Background jobs, local scheduler, desktop launcher, Docker, PostgreSQL and private hosted access | Reuse current deployment and job patterns; no Railway or HomeLab changes |
| Tests | Python, provider fixtures, and Node UI regression checks | Add statistical and persistence checks alongside existing tests |

Provider coverage varies by market and date. Existing final-stat and offer
records do not establish point-in-time lineup, role, play-by-play, or payout
coverage. Audit those datasets and permissions before enabling sport models.
NumPy is not a declared runtime dependency; the first bounded core uses the
standard library. Benchmark it before selecting a vectorization dependency.
