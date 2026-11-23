from __future__ import annotations

import hashlib
import json
import math
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from threading import RLock
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, or_
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from analytics.prediction_evidence import offer_key
from repository.database import SessionLocal, initialize_database
from repository.models.board_offer_observation_model import BoardOfferObservationModel
from repository.models.leg_recommendation_snapshot_model import LegRecommendationSnapshotModel
from repository.models.settings_model import SettingsModel
from repository.repositories.final_stats_repository import FinalStatsRepository
from repository.repositories.player_identity_repository import PlayerIdentityRepository
from services.operation_lock import named_database_operation_lock
from utils.entity_normalization import canonical_person_key
from utils.stat_normalization import canonical_stat_label, stat_alias_labels
from utils.time import utc_now
from utils.ttl_cache import TTLCache


def _bounded_due_rows(session, cursor_key: str, now: datetime, due_text: str,
                      limit: int, *, eligible_only: bool = False) -> list[BoardOfferObservationModel]:
    """Walk pending observations by primary key without grouping the entire board."""
    cursor = session.get(SettingsModel, cursor_key)
    after_id = int(cursor.value) if cursor and cursor.value.isdigit() else 0
    filters = (
        BoardOfferObservationModel.outcome == "",
        BoardOfferObservationModel.scheduled_start != "",
        func.substr(BoardOfferObservationModel.scheduled_start, 1, 19) <= due_text,
        or_(BoardOfferObservationModel.next_settlement_retry_at.is_(None),
            BoardOfferObservationModel.next_settlement_retry_at <= now),
    )
    if eligible_only:
        filters += (BoardOfferObservationModel.eligibility_status.in_(
            ("trackable", "paid_eligible", "paper_only")
        ),)

    scan_limit = min(50_000, max(limit * 100, limit))

    def fetch(start_id: int) -> list[tuple[int, str]]:
        return (session.query(BoardOfferObservationModel.id, BoardOfferObservationModel.market_key)
                .filter(*filters, BoardOfferObservationModel.id > start_id)
                .order_by(BoardOfferObservationModel.id.asc()).limit(scan_limit).all())

    linked_ids = session.query(LegRecommendationSnapshotModel.offer_snapshot_id).filter(
        LegRecommendationSnapshotModel.offer_snapshot_id != ""
    ).distinct()
    linked_rows = session.query(
        BoardOfferObservationModel.id,
        BoardOfferObservationModel.market_key,
        BoardOfferObservationModel.outcome,
        BoardOfferObservationModel.scheduled_start,
        BoardOfferObservationModel.next_settlement_retry_at,
        BoardOfferObservationModel.eligibility_status,
    ).filter(BoardOfferObservationModel.offer_snapshot_id.in_(linked_ids)).limit(10_000).all()
    priority = []
    for row in linked_rows:
        if row.outcome or (eligible_only and row.eligibility_status not in {"trackable", "paid_eligible", "paper_only"}):
            continue
        scheduled = _aware_datetime(row.scheduled_start)
        retry = _aware_datetime(row.next_settlement_retry_at)
        if scheduled is not None and scheduled <= now - timedelta(hours=2) and (retry is None or retry <= now):
            priority.append((row.id, row.market_key))
    candidates = fetch(after_id)
    if not candidates and after_id:
        candidates = fetch(0)
    latest_ids: dict[str, int] = {}
    for row_id, market_key in priority:
        if market_key not in latest_ids and len(latest_ids) >= limit:
            break
        latest_ids[market_key] = row_id
    last_id = 0
    for row_id, market_key in candidates:
        if market_key not in latest_ids and len(latest_ids) >= limit:
            break
        if market_key not in latest_ids:
            latest_ids[market_key] = row_id
        last_id = row_id
    if cursor is None:
        cursor = SettingsModel(key=cursor_key, value="0")
        session.add(cursor)
    cursor.value = str(last_id)
    # Multiple hourly observations can represent one market; settlement below
    # updates all observations for a verified market in the same transaction.
    if not latest_ids:
        return []
    rows = session.query(BoardOfferObservationModel).filter(
        BoardOfferObservationModel.id.in_(latest_ids.values())
    ).all()
    return sorted(rows, key=lambda row: row.id)


class BoardOfferRepository:
    """Captures the complete provider board independently of recommendations."""

    _schema_ready = False
    _summary_cache: TTLCache[dict] = TTLCache()
    _evidence_cache: TTLCache[dict] = TTLCache()
    _summary_lock = RLock()

    @staticmethod
    def _ensure_schema() -> None:
        if BoardOfferRepository._schema_ready:
            return
        initialize_database()
        BoardOfferRepository._schema_ready = True

    @staticmethod
    def invalidate_summary() -> None:
        with BoardOfferRepository._summary_lock:
            BoardOfferRepository._summary_cache.clear()
            BoardOfferRepository._evidence_cache.clear()

    @staticmethod
    def nba_points_shadow_candidates(*, now: datetime | None = None, limit: int = 2000) -> dict:
        """Return fresh, trackable standard lines for today's distinct NBA player-games."""
        return BoardOfferRepository.stat_shadow_candidates("NBA", "Points", now=now, limit=limit)

    @staticmethod
    def stat_shadow_candidates(sport: str, stat: str, *, now: datetime | None = None, limit: int = 2000) -> dict:
        BoardOfferRepository._ensure_schema()
        current = _aware_datetime(now or utc_now())
        assert current is not None
        local_day = current.astimezone(ZoneInfo("America/New_York")).date()
        date_prefixes = (local_day.isoformat(), (local_day + timedelta(days=1)).isoformat())
        row_limit = max(1, min(int(limit), 5000))
        with SessionLocal() as session:
            ranked = (
                session.query(
                    BoardOfferObservationModel.id.label("observation_id"),
                    func.row_number().over(
                        partition_by=(
                            BoardOfferObservationModel.normalized_player_key,
                            BoardOfferObservationModel.scheduled_start,
                        ),
                        order_by=(
                            BoardOfferObservationModel.captured_at.desc(),
                            BoardOfferObservationModel.id.desc(),
                        ),
                    ).label("rank"),
                )
                .filter(
                    BoardOfferObservationModel.sport == sport,
                    BoardOfferObservationModel.stat.in_(stat_alias_labels(stat)),
                    BoardOfferObservationModel.offer_type == "standard",
                    BoardOfferObservationModel.eligibility_status.in_(
                        ("trackable", "paper_only", "paid_eligible")
                    ),
                    BoardOfferObservationModel.captured_at >= (current - timedelta(hours=6)).replace(tzinfo=None),
                    BoardOfferObservationModel.captured_at <= current.replace(tzinfo=None),
                    func.substr(BoardOfferObservationModel.scheduled_start, 1, 10).in_(date_prefixes),
                )
                .subquery()
            )
            observations = (
                session.query(BoardOfferObservationModel)
                .join(ranked, ranked.c.observation_id == BoardOfferObservationModel.id)
                .filter(ranked.c.rank == 1)
                .order_by(BoardOfferObservationModel.scheduled_start.asc(), BoardOfferObservationModel.id.desc())
                .limit(row_limit + 1)
                .all()
            )
            scan_limit_reached = len(observations) > row_limit
            observations = observations[:row_limit]
            selected: dict[tuple[str, str, str], dict] = {}
            for observation in observations:
                start = _aware_datetime(observation.scheduled_start)
                if start is None or start <= current + timedelta(minutes=5) or start.astimezone(ZoneInfo("America/New_York")).date() != local_day:
                    continue
                # The shadow cohort must be settleable against one
                # player in this exact game, not a provider's multi-player combo.
                player = str(observation.player or "").strip()
                team = str(observation.team or "").strip().upper()
                game_teams = [part.strip().upper() for part in str(observation.game or "").split("@")]
                if " + " in player or len(game_teams) != 2 or not team or team not in game_teams:
                    continue
                player_key = observation.normalized_player_key or canonical_person_key(observation.player)
                if not player_key or observation.line is None:
                    continue
                try:
                    provider_payload = json.loads(observation.provider_payload or "{}")
                except (TypeError, ValueError):
                    provider_payload = {}
                selected.setdefault((player_key, start.isoformat(), str(observation.game or "")), {
                    "player": observation.player,
                    "provider_player_id": observation.provider_player_id,
                    "provider_offer_id": observation.provider_offer_id,
                    "provider_game_id": str(provider_payload.get("provider_game_id") or ""),
                    "team": observation.team,
                    "sport": sport,
                    "stat": stat,
                    "direction": "Over",
                    "line": float(observation.line),
                    "platform": observation.provider,
                    "game": observation.game,
                    "game_time": start.isoformat() if sport != "NBA" else observation.scheduled_start,
                    "board_observation_id": observation.id,
                    "board_captured_at": observation.captured_at.isoformat(),
                })
            return {
                "candidates": list(selected.values()),
                "observations_scanned": len(observations),
                "scan_limit_reached": scan_limit_reached,
                "day": local_day.isoformat(),
            }

    @staticmethod
    def record_many(rows: list[dict], provider: str, captured_at: datetime | None = None) -> int:
        if not rows:
            return 0
        BoardOfferRepository._ensure_schema()
        captured = captured_at or utc_now()
        # A changed line receives a distinct offer key immediately. Unchanged
        # offers only need an hourly checkpoint for freshness and audit history.
        bucket = captured.astimezone(UTC).replace(minute=0, second=0, microsecond=0).isoformat()
        prepared_by_key: dict[str, dict] = {}
        for raw in rows:
            row = _prepared_row(raw, provider, bucket)
            if row is not None:
                prepared_by_key.setdefault(row["observation_key"], row)
        prepared = list(prepared_by_key.values())
        if not prepared:
            return 0
        missing_identities = [row for row in prepared if not row.get("player_identity_id")]
        identities = (
            PlayerIdentityRepository.capture_provider_players(missing_identities, provider).get("identity_ids", {})
            if missing_identities else {}
        )
        for row in missing_identities:
            row["player_identity_id"] = identities.get((row["sport"], row["normalized_player_key"]))
        with SessionLocal() as session:
            existing = dict(session.query(
                BoardOfferObservationModel.observation_key,
                BoardOfferObservationModel.offer_snapshot_id,
            ).filter(
                BoardOfferObservationModel.observation_key.in_(row["observation_key"] for row in prepared)
            ).all())
            new_rows = [row for row in prepared if row["observation_key"] not in existing]
            inserts = []
            created = 0
            if new_rows:
                market_keys = {row["market_key"] for row in new_rows}
                opening_rows = (
                    session.query(
                        BoardOfferObservationModel.market_key,
                        func.min(BoardOfferObservationModel.id),
                    )
                    .filter(BoardOfferObservationModel.market_key.in_(market_keys))
                    .group_by(BoardOfferObservationModel.market_key)
                    .all()
                )
                opening_ids = [row_id for _key, row_id in opening_rows]
                openings = dict(session.query(
                    BoardOfferObservationModel.market_key,
                    BoardOfferObservationModel.line,
                ).filter(BoardOfferObservationModel.id.in_(opening_ids)).all()) if opening_ids else {}
                for row in new_rows:
                    row["opening_line"] = openings.get(row["market_key"], row["line"])
                    inserts.append({**row, "captured_at": captured})
                insert_factory = postgres_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
                statement = (insert_factory(BoardOfferObservationModel)
                             .values(inserts)
                             .on_conflict_do_nothing(index_elements=["observation_key"]))
                if session.get_bind().dialect.name == "postgresql":
                    created = len(session.execute(statement.returning(BoardOfferObservationModel.id)).scalars().all())
                else:
                    result = session.execute(statement)
                    created = max(0, int(result.rowcount or 0))
            links = {
                row["observation_key"]: row["offer_snapshot_id"]
                for row in prepared
                if row.get("offer_snapshot_id") and row["observation_key"] in existing
                and not existing[row["observation_key"]]
            }
            if links:
                session.query(BoardOfferObservationModel).filter(
                    BoardOfferObservationModel.observation_key.in_(links),
                    BoardOfferObservationModel.offer_snapshot_id == "",
                ).update(
                    {BoardOfferObservationModel.offer_snapshot_id: case(
                        links, value=BoardOfferObservationModel.observation_key,
                    )},
                    synchronize_session=False,
                )
            if inserts or links:
                session.commit()
            if created:
                BoardOfferRepository.invalidate_summary()
            return created

    @staticmethod
    def attach_analysis(row: dict) -> bool:
        """Attach decision-time model evidence to the latest matching offer."""
        BoardOfferRepository._ensure_schema()
        key = offer_key(row)
        with SessionLocal() as session:
            observation = (
                session.query(BoardOfferObservationModel)
                .filter_by(offer_key=key)
                .order_by(BoardOfferObservationModel.captured_at.desc())
                .first()
            )
            if observation is None:
                # Standard pick'em offers are usually two-sided even when the
                # provider payload defaults to Over. Match the same exact line
                # before applying EdgeIQ's selected direction.
                observation = (
                    session.query(BoardOfferObservationModel)
                    .filter(
                        BoardOfferObservationModel.normalized_player_key
                        == canonical_person_key(row.get("player")),
                        BoardOfferObservationModel.sport
                        == str(row.get("sport") or row.get("league") or "").upper(),
                        BoardOfferObservationModel.stat == canonical_stat_label(row.get("stat")),
                        BoardOfferObservationModel.provider == str(row.get("platform") or ""),
                        BoardOfferObservationModel.line == float(row.get("line") or 0.0),
                        BoardOfferObservationModel.game == str(row.get("game") or ""),
                        BoardOfferObservationModel.scheduled_start == str(row.get("game_time") or ""),
                        BoardOfferObservationModel.offer_type
                        == str(row.get("line_offer_type") or "standard").lower(),
                    )
                    .order_by(BoardOfferObservationModel.captured_at.desc())
                    .first()
                )
            if observation is None:
                return False
            forecast = row.get("forecast_snapshot") or {}
            distribution = forecast.get("distribution") or {}
            observation.projection = _float_or_none(row.get("projection"))
            observation.probability = _float_or_none(row.get("confidence") or row.get("probability"))
            observation.direction = str(row.get("direction") or observation.direction)
            observation.expected_minutes = _float_or_none(distribution.get("expected_minutes"))
            observation.expected_opportunities = _float_or_none(distribution.get("expected_opportunities"))
            observation.model_version = str(row.get("model_version") or "")
            observation.feature_snapshot = json.dumps(forecast, default=str, sort_keys=True)
            observation.eligibility_status = "paid_eligible" if row.get("forecast_paid_eligible") else "paper_only"
            observation.eligibility_reason = str(forecast.get("reason") or "")
            observation.analyzed_at = utc_now()
            session.commit()
            BoardOfferRepository.invalidate_summary()
            return True

    @staticmethod
    def segment_evidence(sport: str, stat: str, provider: str) -> dict:
        BoardOfferRepository._ensure_schema()
        with SessionLocal() as session:
            total = (
                session.query(BoardOfferObservationModel.market_key)
                .filter(
                    BoardOfferObservationModel.sport == str(sport).upper(),
                    BoardOfferObservationModel.stat == canonical_stat_label(stat),
                    BoardOfferObservationModel.provider == provider,
                    BoardOfferObservationModel.outcome.in_(("Win", "Loss", "Push")),
                )
                .distinct().count()
            )
        maturity = "mature" if total >= 500 else "developing" if total >= 200 else "calibrating" if total >= 100 else "thin"
        return {
            "samples": total,
            "maturity": maturity,
            "paid_eligible": total >= 100,
            "next_threshold": 100 if total < 100 else 200 if total < 200 else 500 if total < 500 else total,
        }

    @staticmethod
    def settle_pending(limit: int = 500, now: datetime | None = None) -> dict:
        """Settle each unresolved market once, then update its line history."""
        with named_database_operation_lock("board-offer-settlement") as acquired:
            if not acquired:
                return {
                    "attempted": 0, "settled": 0, "observations_settled": 0,
                    "unresolved": 0, "skipped": True,
                    "message": "A board-offer settlement is already running.",
                }
            return BoardOfferRepository._settle_pending_locked(limit=limit, now=now)

    @staticmethod
    def _settle_pending_locked(limit: int = 500, now: datetime | None = None) -> dict:
        BoardOfferRepository._ensure_schema()
        current = _aware_datetime(now or utc_now())
        assert current is not None
        due_before = current - timedelta(hours=2)
        due_text = due_before.strftime("%Y-%m-%dT%H:%M:%S")
        with SessionLocal() as session:
            rows = _bounded_due_rows(
                session, "board_settlement_cursor", current, due_text,
                max(1, min(int(limit), 2000)),
            )
            settled = 0
            observations_settled = 0
            unresolved = 0
            attempted = 0
            final_cache: dict[tuple[object, ...], dict | None] = {}
            for row in rows:
                scheduled = _aware_datetime(row.scheduled_start)
                if scheduled is None or scheduled > due_before:
                    continue
                attempted += 1
                attempt_number = int(row.settlement_attempts or 0) + 1
                lookup_key = _final_lookup_key(row)
                if lookup_key not in final_cache:
                    final_cache[lookup_key] = FinalStatsRepository.find_result({
                        "player": row.player,
                        "player_identity_id": row.player_identity_id,
                        "provider_player_id": row.provider_player_id,
                        "team": row.team,
                        "sport": row.sport,
                        "stat": row.stat,
                        "game": row.game,
                        "game_time": row.scheduled_start,
                        "platform": row.provider,
                    })
                final = final_cache[lookup_key]
                source = str((final or {}).get("source") or "").strip()
                if not final or source.lower() in {
                    "", "unknown", "unmatched", "projection_estimate", "integrity_quarantine", "actual_provider",
                } or str(final.get("status") or "played").lower() not in {"played", "dnp"}:
                    _defer_settlement(
                        row,
                        current,
                        str((final or {}).get("reason") or "Waiting for a verified final box score."),
                    )
                    unresolved += 1
                    continue
                if row.offer_snapshot_id:
                    scheduled_day = scheduled.astimezone(ZoneInfo("America/New_York")).date().isoformat()
                    if str(final.get("game_date") or "") != scheduled_day:
                        _defer_settlement(row, current, "Final box score does not match the offer's scheduled game date.")
                        unresolved += 1
                        continue
                try:
                    actual = float(final["actual"])
                except (KeyError, TypeError, ValueError):
                    _defer_settlement(row, current, "The final-stat provider returned an invalid result.")
                    unresolved += 1
                    continue
                if not math.isfinite(actual):
                    _defer_settlement(row, current, "The final-stat provider returned a non-finite result.")
                    unresolved += 1
                    continue
                latest = (
                    session.query(BoardOfferObservationModel.line)
                    .filter_by(market_key=row.market_key)
                    .order_by(BoardOfferObservationModel.captured_at.desc())
                    .first()
                )
                closing_line = float(latest[0]) if latest else row.line
                market_rows = (
                    session.query(BoardOfferObservationModel)
                    .filter_by(market_key=row.market_key, outcome="")
                    .all()
                )
                for observation in market_rows:
                    observation.actual = actual
                    observation.outcome_source = source
                    observation.final_game_date = str(final.get("game_date") or "")
                    observation.outcome = "Push" if actual == observation.line else (
                        "Win"
                        if (actual > observation.line) == (observation.direction.lower() == "over")
                        else "Loss"
                    )
                    if str(final.get("status") or "played").lower() == "dnp":
                        observation.outcome = "Push"
                    observation.settled_at = utc_now()
                    observation.closing_line = closing_line
                    observation.settlement_attempts = attempt_number
                    observation.last_settlement_attempt_at = current
                    observation.next_settlement_retry_at = None
                    observation.settlement_block_reason = ""
                observations_settled += len(market_rows)
                settled += 1
            session.commit()
            if attempted:
                BoardOfferRepository.invalidate_summary()
        return {
            "attempted": attempted,
            "settled": settled,
            "observations_settled": observations_settled,
            "unresolved": unresolved,
        }

    @staticmethod
    def outcome_for_snapshot(snapshot_id: str, direction: str) -> dict:
        """Read the settled complete-board result without assuming the offered direction."""
        BoardOfferRepository._ensure_schema()
        if direction not in {"Over", "Under"}:
            return {"status": "invalid_direction", "offer_snapshot_id": snapshot_id}
        with SessionLocal() as session:
            row = (
                session.query(BoardOfferObservationModel)
                .filter_by(offer_snapshot_id=snapshot_id)
                .order_by(BoardOfferObservationModel.captured_at.desc(), BoardOfferObservationModel.id.desc())
                .first()
            )
            if row is None:
                return {"status": "not_captured", "offer_snapshot_id": snapshot_id}
            if not row.outcome or row.actual is None or not row.final_game_date:
                return {
                    "status": "pending", "offer_snapshot_id": snapshot_id,
                    "reason": row.settlement_block_reason or "Waiting for a matching final box score.",
                    "attempts": int(row.settlement_attempts or 0),
                }
            result = "Push" if row.outcome == "Push" or row.actual == row.line else (
                "Win" if (row.actual > row.line) == (direction == "Over") else "Loss"
            )
            return {
                "status": "settled", "offer_snapshot_id": snapshot_id,
                "direction": direction, "result": result, "actual": row.actual,
                "line": row.line, "source": row.outcome_source,
                "game_date": row.final_game_date,
                "settled_at": row.settled_at.isoformat() if row.settled_at else "",
            }

    @staticmethod
    def settlement_entries(limit: int = 500, now: datetime | None = None) -> list[dict]:
        """Build synthetic entries so complete-board offers trigger official final-stat retrieval."""
        BoardOfferRepository._ensure_schema()
        current = _aware_datetime(now or utc_now())
        assert current is not None
        due_before = current - timedelta(hours=2)
        due_text = due_before.strftime("%Y-%m-%dT%H:%M:%S")
        with SessionLocal() as session:
            rows = _bounded_due_rows(
                session, "board_retrieval_cursor", current, due_text,
                max(1, min(int(limit), 4000)), eligible_only=True,
            )
            props: list[dict] = []
            seen: set[str] = set()
            for row in rows:
                if row.market_key in seen:
                    continue
                scheduled = _aware_datetime(row.scheduled_start)
                if scheduled is None or scheduled > due_before:
                    continue
                seen.add(row.market_key)
                props.append({
                    "player": row.player,
                    "player_identity_id": row.player_identity_id,
                    "provider_player_id": row.provider_player_id,
                    "player_provider": row.provider,
                    "team": row.team,
                    "sport": row.sport,
                    "stat": row.stat,
                    "line": row.line,
                    "direction": row.direction,
                    "game": row.game,
                    "game_time": row.scheduled_start,
                    "platform": row.provider,
                })
                if len(props) >= limit:
                    break
            session.commit()
        return [{"placed_at": current, "entry_mode": "complete_board", "props": props}] if props else []

    @staticmethod
    def evidence_report() -> dict:
        """Summarize independent complete-board outcomes and analyzed model performance."""
        BoardOfferRepository._ensure_schema()
        with BoardOfferRepository._summary_lock:
            cached = BoardOfferRepository._evidence_cache.get_or_none()
            if cached is not None:
                return {**deepcopy(cached), "cache": {"hit": True, "ttl_seconds": 300}}
        with SessionLocal() as session:
            independent_count = session.query(
                func.count(func.distinct(BoardOfferObservationModel.market_key))
            ).scalar() or 0
            analyzed_count = session.query(
                func.count(func.distinct(BoardOfferObservationModel.market_key))
            ).filter(BoardOfferObservationModel.analyzed_at.is_not(None)).scalar() or 0
            latest_settled_ids = session.query(
                func.max(BoardOfferObservationModel.id).label("id")
            ).filter(
                BoardOfferObservationModel.outcome.in_(("Win", "Loss", "Push"))
            ).group_by(BoardOfferObservationModel.market_key).subquery()
            settled = session.query(BoardOfferObservationModel).join(
                latest_settled_ids, BoardOfferObservationModel.id == latest_settled_ids.c.id
            ).all()
        decisions = [row for row in settled if row.outcome in {"Win", "Loss"}]
        analyzed = [row for row in decisions if row.analyzed_at is not None and row.probability is not None]
        selected_keys = {row.market_key for row in analyzed}
        baseline = [row for row in decisions if row.market_key not in selected_keys]
        payload = {
            "coverage": {
                "independent_offers": independent_count,
                "settled_offers": len(settled),
                "unresolved_offers": max(0, independent_count - len(settled)),
                "analyzed_offers": analyzed_count,
                "rejected_or_unselected": max(0, independent_count - analyzed_count),
                "settlement_rate": round(len(settled) / independent_count * 100.0, 1) if independent_count else 0.0,
            },
            "model": _evidence_metrics(analyzed),
            "baseline": _evidence_metrics(baseline),
            "selection_lift": round(_hit_rate(analyzed) - _hit_rate(baseline), 1) if analyzed and baseline else None,
            "by_model_version": _grouped_evidence(analyzed, lambda row: row.model_version or "Unversioned"),
            "by_sport": _grouped_evidence(analyzed, lambda row: row.sport),
            "by_stat": _grouped_evidence(analyzed, lambda row: row.stat, limit=8),
            "by_provider": _grouped_evidence(analyzed, lambda row: row.provider),
            "message": "Complete-board evidence includes provider offers EdgeIQ selected, rejected, and never recommended.",
        }
        with BoardOfferRepository._summary_lock:
            BoardOfferRepository._evidence_cache.set(deepcopy(payload), ttl=300.0)
        return {**payload, "cache": {"hit": False, "ttl_seconds": 300}}

    @staticmethod
    def summary() -> dict:
        BoardOfferRepository._ensure_schema()
        with BoardOfferRepository._summary_lock:
            cached = BoardOfferRepository._summary_cache.get_or_none()
            if cached is not None:
                return {**cached, "cache": {"hit": True, "ttl_seconds": 120}}
        current = utc_now()
        with SessionLocal() as session:
            total = session.query(BoardOfferObservationModel).count()
            settled = session.query(BoardOfferObservationModel).filter(
                BoardOfferObservationModel.outcome.in_(("Win", "Loss", "Push"))
            ).count()
            analyzed = session.query(BoardOfferObservationModel).filter(
                BoardOfferObservationModel.analyzed_at.is_not(None)
            ).count()
            deferred = session.query(BoardOfferObservationModel).filter(
                BoardOfferObservationModel.outcome == "",
                BoardOfferObservationModel.next_settlement_retry_at.is_not(None),
            ).count()
            retry_due = session.query(BoardOfferObservationModel).filter(
                BoardOfferObservationModel.outcome == "",
                BoardOfferObservationModel.next_settlement_retry_at.is_not(None),
                BoardOfferObservationModel.next_settlement_retry_at <= current,
            ).count()
            retry_rows = (
                session.query(BoardOfferObservationModel)
                .filter(
                    BoardOfferObservationModel.outcome == "",
                    BoardOfferObservationModel.next_settlement_retry_at.is_not(None),
                )
                .order_by(BoardOfferObservationModel.next_settlement_retry_at.asc())
                .limit(5)
                .all()
            )
            providers = dict(
                session.query(BoardOfferObservationModel.provider, func.count(BoardOfferObservationModel.id))
                .group_by(BoardOfferObservationModel.provider).all()
            )
        payload = {
            "observations": total,
            "analyzed": analyzed,
            "settled": settled,
            "rejected_or_unselected": max(0, total - analyzed),
            "providers": providers,
            "settlement_retry": {
                "deferred": deferred,
                "due": retry_due,
                "items": [
                    {
                        "player": row.player,
                        "sport": row.sport,
                        "stat": row.stat,
                        "game": row.game,
                        "provider": row.provider,
                        "attempts": int(row.settlement_attempts or 0),
                        "last_attempt_at": _iso_datetime(row.last_settlement_attempt_at),
                        "next_retry_at": _iso_datetime(row.next_settlement_retry_at),
                        "blocking_reason": row.settlement_block_reason
                        or "Waiting for a verified final box score.",
                    }
                    for row in retry_rows
                ],
                "message": (
                    f"{retry_due:,} provider-board markets are ready for another verification attempt."
                    if retry_due
                    else f"{deferred:,} unresolved markets are waiting for their next retry."
                    if deferred
                    else "No provider-board settlement retries are waiting."
                ),
            },
            "selection_bias_protection": True,
        }
        with BoardOfferRepository._summary_lock:
            BoardOfferRepository._summary_cache.set(payload, ttl=120.0)
        return {**payload, "cache": {"hit": False, "ttl_seconds": 120}}


def _prepared_row(raw: dict, provider: str, bucket: str) -> dict | None:
    player = str(raw.get("player") or raw.get("player_name") or "").strip()
    sport = str(raw.get("league") or raw.get("sport") or "").strip().upper()
    stat = canonical_stat_label(raw.get("stat") or "")
    if not player or not sport or not stat or raw.get("line") in (None, ""):
        return None
    payload = {
        **raw,
        "player": player,
        "sport": sport,
        "stat": stat,
        "platform": str(raw.get("platform") or provider),
        "direction": str(raw.get("direction") or "Over"),
    }
    market_parts = (
        canonical_person_key(player), sport, stat,
        str(payload.get("platform") or "").lower(),
        str(payload.get("game_id") or payload.get("event_id") or payload.get("game") or "").lower(),
        str(payload.get("game_time") or "")[:10],
        str(payload.get("direction") or "Over").lower(),
        str(payload.get("line_offer_type") or payload.get("odds_type") or "standard").lower(),
    )
    market = hashlib.sha256("|".join(market_parts).encode()).hexdigest()
    offer = offer_key(payload)
    observation = hashlib.sha256(f"{offer}|{float(raw['line']):.4f}|{bucket}".encode()).hexdigest()
    context = {
        key: raw.get(key) for key in (
            "injury_status", "lineup_status", "starter_status", "role", "position",
            "season_type", "home_away", "rest_days", "schedule_context",
        ) if raw.get(key) not in (None, "")
    }
    eligible = bool(raw.get("end_to_end_confirmed"))
    return {
        "observation_key": observation,
        "market_key": market,
        "offer_key": offer,
        "offer_snapshot_id": str(raw.get("offer_snapshot_id") or ""),
        "provider": str(raw.get("platform") or provider),
        "provider_offer_id": str(raw.get("provider_offer_id") or raw.get("projection_id") or raw.get("id") or ""),
        "provider_player_id": str(raw.get("provider_player_id") or raw.get("player_id") or ""),
        "player_identity_id": raw.get("player_identity_id"),
        "normalized_player_key": canonical_person_key(player),
        "player": player,
        "team": str(raw.get("team") or ""),
        "opponent": str(raw.get("opponent") or ""),
        "sport": sport,
        "stat": stat,
        "direction": str(raw.get("direction") or "Over"),
        "line": float(raw["line"]),
        "closing_line": None,
        "offer_type": str(raw.get("line_offer_type") or raw.get("odds_type") or "standard").lower(),
        "payout_multiplier": _float_or_none(raw.get("payout_multiplier") or raw.get("multiplier")),
        "game_id": str(raw.get("game_id") or raw.get("event_id") or ""),
        "game": str(raw.get("game") or ""),
        "scheduled_start": str(raw.get("game_time") or raw.get("scheduled_start") or ""),
        "home_away": str(raw.get("home_away") or ""),
        "rest_days": _float_or_none(raw.get("rest_days")),
        "context_snapshot": json.dumps(context, default=str, sort_keys=True),
        "provider_payload": json.dumps(raw, default=str, sort_keys=True),
        "eligibility_status": "trackable" if eligible else "unreviewed",
        "eligibility_reason": str(raw.get("eligibility_reason") or ""),
    }


def _float_or_none(value: object) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _aware_datetime(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _defer_settlement(
    row: BoardOfferObservationModel,
    attempted_at: datetime,
    reason: str,
) -> None:
    attempts = int(row.settlement_attempts or 0) + 1
    delay_minutes = min(24 * 60, 30 * (2 ** min(attempts - 1, 6)))
    row.settlement_attempts = attempts
    row.last_settlement_attempt_at = attempted_at
    row.next_settlement_retry_at = attempted_at + timedelta(minutes=delay_minutes)
    row.settlement_block_reason = reason.strip() or "Waiting for a verified final box score."


def _final_lookup_key(row: BoardOfferObservationModel) -> tuple[object, ...]:
    identity = row.player_identity_id or canonical_person_key(row.player)
    game = row.game_id or str(row.game or "").strip().lower()
    return (
        identity,
        str(row.sport or "").upper(),
        canonical_stat_label(row.stat),
        game,
        str(row.scheduled_start or "")[:10],
    )


def _iso_datetime(value: datetime | None) -> str:
    if value is None:
        return ""
    aware = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return aware.isoformat()


def _hit_rate(rows: list[BoardOfferObservationModel]) -> float:
    return sum(row.outcome == "Win" for row in rows) / len(rows) * 100.0 if rows else 0.0


def _evidence_metrics(rows: list[BoardOfferObservationModel]) -> dict:
    wins = sum(row.outcome == "Win" for row in rows)
    probabilities = [max(0.0, min(1.0, float(row.probability) / 100.0)) for row in rows if row.probability is not None]
    probability_rows = [row for row in rows if row.probability is not None]
    brier = (
        sum((probability - (1.0 if row.outcome == "Win" else 0.0)) ** 2 for probability, row in zip(probabilities, probability_rows, strict=False))
        / len(probability_rows)
        if probability_rows else None
    )
    clv_rows = [row for row in rows if row.closing_line is not None]
    favorable_clv = [
        (float(row.closing_line) - row.line) * (1 if row.direction.lower() == "over" else -1)
        for row in clv_rows
    ]
    return {
        "samples": len(rows),
        "wins": wins,
        "losses": len(rows) - wins,
        "hit_rate": round(_hit_rate(rows), 1),
        "average_probability": round(sum(probabilities) / len(probabilities) * 100.0, 1) if probabilities else None,
        "brier_score": round(brier, 4) if brier is not None else None,
        "calibration_gap": round(_hit_rate(probability_rows) - (sum(probabilities) / len(probabilities) * 100.0), 1) if probabilities else None,
        "average_clv": round(sum(favorable_clv) / len(favorable_clv), 3) if favorable_clv else None,
    }


def _grouped_evidence(rows: list[BoardOfferObservationModel], key_fn, limit: int = 12) -> list[dict]:
    grouped: dict[str, list[BoardOfferObservationModel]] = {}
    for row in rows:
        grouped.setdefault(str(key_fn(row) or "Unknown"), []).append(row)
    metrics = [{"name": name, **_evidence_metrics(values)} for name, values in grouped.items()]
    metrics.sort(key=lambda row: row["samples"], reverse=True)
    return metrics[:limit]
