"""Restore only two confirmed Today paper cards, never provider verification."""
import base64
import json
import zlib
from pathlib import Path

from repository.database import engine


def main():
    if engine.url.get_backend_name() != "postgresql" or engine.url.host not in ("localhost", "127.0.0.1", "::1", None):
        raise RuntimeError("Local PostgreSQL required")
    with engine.begin() as c:
        rows = c.exec_driver_sql("""select id,audit_snapshot,recommended_by_app,result,entry_mode
            from entries where id in (3316,3806) and status='Settled' for update""").all()
        if len(rows) != 2:
            raise ValueError("Missing cards")
        changes = []
        for entry_id, audit, flag, result, mode in rows:
            a = json.loads(audit)
            if flag or a.get("source") or mode != "paper" or result != "Loss" or a.get("recommended_by_app"):
                raise ValueError("Unexpected card state")
            sid = a["recommendation_snapshot_id"]
            v = c.exec_driver_sql("select payload from recommendation_snapshots where snapshot_id=%s", (sid,)).scalar_one()
            snap = json.loads(zlib.decompress(base64.b64decode(v[7:])) if v.startswith("zlib64:") else v)
            legs = c.exec_driver_sql("""select player_name,stat,line,direction,platform,game_time,provider_offer_id,
                leg_recommendation_snapshot_id,offer_snapshot_id,recommendation_snapshot_id
                from entry_props where entry_id=%s""", (entry_id,)).all()
            fields = ("player","stat","line","direction","platform","game_time","provider_offer_id",
                      "leg_recommendation_snapshot_id","offer_snapshot_id")
            if len(legs) != 2 or not all(l[9] == sid and all(l[6:9]) for l in legs):
                raise ValueError("Missing lineage")
            if not any(sorted(tuple(p.get(k) for k in fields) for p in card["props"]) ==
                       sorted(tuple(l[:9]) for l in legs) for card in snap["daily_briefing"]["sections"]["candidate"]):
                raise ValueError("Card changed")
            a["recommendation_origin_repair"] = dict(previous=False, source="daily_briefing.candidate", snapshot_id=sid)
            a["recommended_by_app"] = True
            changes.append((json.dumps(a), entry_id))
        with Path("artifacts/december-origin-backup-3316-3806.json").open("x") as f:
            json.dump([list(r) for r in rows], f)
        for change in changes:
            if c.exec_driver_sql("update entries set audit_snapshot=%s,recommended_by_app=true where id=%s and not recommended_by_app", change).rowcount != 1:
                raise ValueError("Unexpected update count")
    print("Restored", len(changes))


if __name__ == "__main__":
    main()
