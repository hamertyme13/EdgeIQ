"""Run with python -m scripts.score_simlab_prop_calibration against local PostgreSQL."""

import json

from analytics.simlab_prop_calibration import FROZEN_CUTOFF, FROZEN_OFFSETS, evaluate


def read_forecasts():
    from repository.database import engine

    if engine.url.get_backend_name() != "postgresql" or engine.url.host not in {"localhost", "127.0.0.1", "::1", None}:
        raise RuntimeError("Local PostgreSQL required.")
    with engine.connect() as connection:
        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
        rows = connection.exec_driver_sql("""
            SELECT p.*, e.placed_at, e.settled_at AS card_settled, e.status, e.audit_snapshot,
                (SELECT count(*) FROM entry_props ep WHERE ep.entry_id = e.id) AS card_size
            FROM prediction_records p JOIN entries e ON e.id = p.entry_id
            WHERE p.sport IN ('NBA', 'NFL') AND e.placed_at >= '2026-10-01'
        """).mappings().all()
    result = []
    for row in rows:
        record = dict(row)
        audit = json.loads(record.pop("audit_snapshot") or "{}")
        record["matrix"] = (audit.get("model_payout_analysis") or {}).get("correlation_matrix")
        result.append(record)
    return result


def main():
    rows = read_forecasts()
    print(json.dumps(evaluate(rows, FROZEN_CUTOFF, frozen_offsets=FROZEN_OFFSETS)))


if __name__ == "__main__":
    main()
