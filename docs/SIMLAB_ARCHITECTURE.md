# SimLab architecture

Research flow: approved point-in-time data → versioned inputs → seeded
simulator → probability summary → persisted evidence → verified settlement
evaluation. The initial engine is a pure analytics module. It does not read the
ledger, call providers, or alter recommendations.

Keep outcome probabilities, Monte Carlo sampling error, and model uncertainty
separate. The current engine makes no claim about model uncertainty. Future
runs should store input provenance, model version and exact parameters before
settlement. API and background job boundaries should use the existing FastAPI,
SQLAlchemy, Alembic, and job manager patterns.
