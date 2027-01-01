import json
import math
import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from analytics.card_outcome_audit import audit_card_outcomes, standard_line_accuracy
from analytics.pickem_payouts import PayoutConfirmationRequired, payout_schedule, settlement_return_multiplier
from models.entry import Entry
from models.stat_type import StatType
from repository.database import SessionLocal, initialize_database
from repository.models.entry_model import EntryModel
from repository.models.entry_prop_model import EntryPropModel
from repository.models.prediction_record_model import PredictionRecordModel
from repository.repositories.player_identity_repository import PlayerIdentityRepository
from repository.repositories.prediction_ledger_repository import PredictionLedgerRepository
from utils.prop_plausibility import prop_line_plausibility
from utils.time import utc_now


class EntryRepository:
    _schema_ready = False
    DEFAULT_WAGER = 10.0
    DEFAULT_MULTIPLIERS = {
        2: 3.0,
        3: 5.0,
        4: 10.0,
        5: 20.0,
        6: 37.5,
    }
    TEAM_ALIASES = {
        "LAS": "LA",
        "LVA": "LA",
        "NYL": "NY",
        "PHO": "PHX",
        "GSV": "GS",
    }

    @staticmethod
    def settled_page(limit: int, offset: int = 0, *, entry_id: int | None = None,
                     mode: str | None = None, platform: str | None = None) -> tuple[list[dict], int]:
        EntryRepository._ensure_schema()
        filters = [EntryModel.status == "Settled"]
        if entry_id is not None:
            filters.append(EntryModel.id == entry_id)
        if mode:
            filters.append(EntryModel.entry_mode == mode)
        if platform:
            filters.append(EntryModel.platform == platform)
        with SessionLocal() as session:
            total = int(session.scalar(select(func.count()).select_from(EntryModel).where(*filters)) or 0)
            entries = list(session.scalars(select(EntryModel).where(*filters).order_by(
                EntryModel.created_at.desc(), EntryModel.id.desc(),
            ).limit(limit).offset(offset)))
            grouped = EntryRepository._props_by_entry(session, entries)
            return [EntryRepository._entry_dict(session, entry, grouped.get(entry.id, []))
                    for entry in entries], total

    @staticmethod
    def paid_stake_between(start: datetime, end: datetime) -> float:
        """Sum recorded paid wagers placed in a half-open time window."""
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            return float(session.scalar(select(func.sum(EntryModel.wager)).where(
                EntryModel.entry_mode == "real",
                EntryModel.status.in_(("Pending", "Settled")),
                EntryModel.placed_at >= start,
                EntryModel.placed_at < end,
                EntryModel.wager > 0,
            )) or 0)

    @staticmethod
    def realized_paid_profit_between(start: datetime, end: datetime) -> float:
        """Sum net paid profit by settlement time, not placement time."""
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            return float(session.scalar(select(func.sum(EntryModel.profit)).where(
                EntryModel.entry_mode == "real",
                EntryModel.status == "Settled",
                EntryModel.settled_at >= start,
                EntryModel.settled_at < end,
                EntryModel.wager > 0,
            )) or 0)

    @staticmethod
    def _ensure_schema() -> None:
        if EntryRepository._schema_ready:
            return
        initialize_database()
        EntryRepository._schema_ready = True

    @staticmethod
    def save(
        entry: Entry,
        status: str = "Draft",
        result: str = "",
        wager: float = 0.0,
        multiplier: float = 1.0,
        recommended_by_app: bool = False,
        audit_snapshot: str = "",
        entry_mode: str = "real",
        payout_type: str = "standard",
        *,
        payout: dict | None = None,
        analysis: dict | None = None,
    ) -> int:
        """Persist an entry.

        When ``payout`` and ``analysis`` are supplied (pre-computed by the
        service layer via ``entry_creation_service.prepare_entry_analysis``),
        the repository skips recomputing them.  CLI / GUI callers that omit
        these kwargs trigger the internal fallback so they keep working unchanged.
        """

        EntryRepository._ensure_schema()
        session: Session = SessionLocal()

        try:
            if payout is None or analysis is None:
                from web.application.entry_creation_service import prepare_entry_analysis

                payout, analysis = prepare_entry_analysis(
                    entry,
                    payout_type=payout_type,
                    multiplier=multiplier,
                    audit_snapshot=audit_snapshot,
                )
            wager = round(float(wager or 0), 2)
            multiplier = round(float(multiplier or 1), 2)
            potential_payout = round(wager * multiplier, 2)
            entry_mode = EntryRepository._normalize_entry_mode(entry_mode)
            identities = [
                None if prop.stat == StatType.GAME_WINNER else PlayerIdentityRepository.resolve(
                    prop.player.name,
                    prop.player.sport,
                    prop.player.team,
                    getattr(prop, "player_provider", "") or prop.platform.value,
                    getattr(prop, "provider_player_id", ""),
                )
                for prop in entry.props
            ]

            entry_model = EntryModel(
                platform=entry.platform.value,
                average_confidence=entry.average_confidence,
                average_edge=entry.average_edge,
                grade=analysis["grade"],
                recommendation=analysis["action"],
                wager=wager,
                multiplier=multiplier,
                payout_type=payout["payout_type"],
                payout_table_snapshot=json.dumps(payout),
                expected_return=payout["expected_return"],
                expected_value=payout["expected_value"],
                potential_payout=potential_payout,
                profit=EntryRepository._profit_for_result(result, wager, multiplier),
                status=status,
                result=result,
                entry_mode=entry_mode,
                recommended_by_app=bool(recommended_by_app),
                audit_snapshot=audit_snapshot or "",
                placed_at=utc_now() if status == "Pending" else None,
            )

            session.add(entry_model)
            session.flush()

            try:
                audit = json.loads(audit_snapshot or "{}")
            except (TypeError, ValueError):
                audit = {}
            unconfirmed = set(audit.get("settlement_identity_unconfirmed", [])) if isinstance(audit, dict) else set()
            for index, (prop, identity) in enumerate(zip(entry.props, identities, strict=False), start=1):

                prop_model = EntryPropModel(
                    entry_id=entry_model.id,
                    player_name=prop.player.name,
                    player_identity_id=identity["id"] if identity else getattr(prop, "player_identity_id", None),
                    player_provider=getattr(prop, "player_provider", "") or prop.platform.value,
                    provider_player_id=getattr(prop, "provider_player_id", "") or "",
                    provider_event_id=getattr(prop, "provider_event_id", "") or "",
                    provider_offer_id=getattr(prop, "provider_offer_id", "") or "",
                    offer_snapshot_id=getattr(prop, "offer_snapshot_id", "") or "",
                    recommendation_snapshot_id=getattr(prop, "recommendation_snapshot_id", "") or "",
                    leg_recommendation_snapshot_id=getattr(prop, "leg_recommendation_snapshot_id", "") or "",
                    team=prop.player.team,
                    sport=prop.player.sport,
                    stat=prop.stat.value,
                    line=prop.line,
                    projection=prop.projection,
                    edge=prop.edge,
                    confidence=prop.confidence,
                    direction=prop.direction,
                    platform=prop.platform.value,
                    game=getattr(prop, "game", ""),
                    game_time=getattr(prop, "game_time", ""),
                    position=getattr(prop, "position", ""),
                    baseline_line=getattr(prop, "baseline_line", None),
                    standard_line=getattr(prop, "standard_line", None),
                    line_offer_type=getattr(prop, "line_offer_type", "standard") or "standard",
                    adjusted_line=bool(getattr(prop, "adjusted_line", False)),
                    is_discounted_line=bool(getattr(prop, "is_discounted_line", False)),
                    is_premium_line=bool(getattr(prop, "is_premium_line", False)),
                    line_discount=float(getattr(prop, "line_discount", 0.0) or 0.0),
                    projection_source=getattr(prop, "projection_source", "") or "",
                    auto_projected=bool(getattr(prop, "auto_projected", False)),
                )

                session.add(prop_model)
                session.flush()
                PredictionLedgerRepository.record(
                    session,
                    entry_model,
                    prop_model,
                    prop,
                    entry_model.payout_table_snapshot,
                    quarantine=index in unconfirmed,
                )

            session.commit()
            return entry_model.id

        except Exception:

            session.rollback()
            raise

        finally:

            session.close()

    @staticmethod
    def quarantine_implausible_markets(*, dry_run: bool = True) -> dict:
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            rows = (
                session.query(EntryPropModel, EntryModel)
                .join(EntryModel, EntryModel.id == EntryPropModel.entry_id)
                .order_by(EntryModel.id.asc(), EntryPropModel.id.asc())
                .all()
            )
            affected: dict[int, dict] = {}
            for prop, entry in rows:
                validation = prop_line_plausibility({
                    "sport": prop.sport,
                    "stat": prop.stat,
                    "line": prop.line,
                })
                if validation.valid:
                    continue
                item = affected.setdefault(entry.id, {
                    "entry": entry,
                    "props": [],
                    "already_quarantined": entry.status == "Excluded",
                })
                item["props"].append({
                    "entry_prop_id": prop.id,
                    "player": prop.player_name,
                    **validation.as_dict(),
                })

            candidates = [item for item in affected.values() if not item["already_quarantined"]]
            if not dry_run:
                for item in candidates:
                    entry = item["entry"]
                    try:
                        audit = json.loads(entry.audit_snapshot or "{}")
                    except (TypeError, ValueError):
                        audit = {}
                    audit["integrity_quarantine"] = {
                        "schema_version": 1,
                        "quarantined_at": utc_now().isoformat(),
                        "reason": "One or more market lines failed sport/stat plausibility validation.",
                        "original": {
                            "status": entry.status,
                            "result": entry.result,
                            "profit": float(entry.profit or 0.0),
                        },
                        "props": item["props"],
                    }
                    entry.audit_snapshot = json.dumps(audit, sort_keys=True)
                    entry.status = "Excluded"
                    entry.result = ""
                    entry.profit = 0.0
                    entry.settled_at = utc_now()
                    prop_ids = [int(row["entry_prop_id"]) for row in item["props"]]
                    invalid_props = session.query(EntryPropModel).filter(EntryPropModel.id.in_(prop_ids)).all()
                    for prop in invalid_props:
                        prop.final_result = ""
                        prop.final_source = "integrity_quarantine"
                        prop.final_status = "quarantined"
                    predictions = (
                        session.query(PredictionRecordModel)
                        .filter(PredictionRecordModel.entry_prop_id.in_(prop_ids))
                        .all()
                    )
                    for prediction in predictions:
                        prediction.legacy_quarantined = True
                session.commit()

            details = [
                {
                    "entry_id": int(item["entry"].id),
                    "entry_mode": str(item["entry"].entry_mode or "real"),
                    "status": str(item["entry"].status or ""),
                    "already_quarantined": bool(item["already_quarantined"]),
                    "props": item["props"],
                }
                for item in affected.values()
            ]
            return {
                "dry_run": dry_run,
                "affected_entries": len(affected),
                "candidate_entries": len(candidates),
                "invalid_props": sum(len(item["props"]) for item in affected.values()),
                "quarantined_entries": 0 if dry_run else len(candidates),
                "details": details[:200],
            }

    @staticmethod
    def pending() -> list[dict]:
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            entries = (
                session.query(EntryModel)
                .filter(EntryModel.status == "Pending")
                .order_by(EntryModel.placed_at.desc(), EntryModel.created_at.desc())
                .all()
            )
            props_by_entry = EntryRepository._props_by_entry(session, entries)

            rows: list[dict] = []
            for entry in entries:
                props = props_by_entry.get(entry.id, [])
                rows.append({
                    "id": entry.id,
                    "platform": entry.platform,
                    "average_confidence": entry.average_confidence,
                    "average_edge": entry.average_edge,
                    "wager": entry.wager or 0.0,
                    "multiplier": entry.multiplier or 1.0,
                    "payout_type": getattr(entry, "payout_type", "standard") or "standard",
                    "payout_table_snapshot": getattr(entry, "payout_table_snapshot", "") or "",
                    "expected_return": float(getattr(entry, "expected_return", 0.0) or 0.0),
                    "expected_value": float(getattr(entry, "expected_value", 0.0) or 0.0),
                    "potential_payout": entry.potential_payout or 0.0,
                    "profit": entry.profit or 0.0,
                    "status": entry.status,
                    "result": entry.result,
                    "entry_mode": getattr(entry, "entry_mode", "real") or "real",
                    "recommended_by_app": bool(getattr(entry, "recommended_by_app", False)),
                    "audit_snapshot": getattr(entry, "audit_snapshot", "") or "",
                    "placed_at": entry.placed_at,
                    "props": [
                        {
                            "player": prop.player_name,
                            "entry_prop_id": prop.id,
                            "player_identity_id": getattr(prop, "player_identity_id", None),
                            "player_provider": getattr(prop, "player_provider", "") or "",
                            "provider_player_id": getattr(prop, "provider_player_id", "") or "",
                            "provider_event_id": getattr(prop, "provider_event_id", "") or "",
                            "provider_offer_id": getattr(prop, "provider_offer_id", "") or "",
                            "offer_snapshot_id": getattr(prop, "offer_snapshot_id", "") or "",
                            "recommendation_snapshot_id": getattr(prop, "recommendation_snapshot_id", "") or "",
                            "leg_recommendation_snapshot_id": getattr(prop, "leg_recommendation_snapshot_id", "") or "",
                            "team": prop.team,
                            "sport": prop.sport,
                            "stat": prop.stat,
                            "line": prop.line,
                            "projection": prop.projection,
                            "edge": prop.edge,
                            "confidence": prop.confidence,
                            "direction": prop.direction or "Over",
                            "platform": prop.platform,
                            "game": prop.game,
                            "game_time": getattr(prop, "game_time", "") or "",
                            "position": getattr(prop, "position", "") or "",
                            "baseline_line": getattr(prop, "baseline_line", None),
                            "standard_line": getattr(prop, "standard_line", None),
                            "line_offer_type": getattr(prop, "line_offer_type", "standard") or "standard",
                            "adjusted_line": bool(getattr(prop, "adjusted_line", False)),
                            "is_discounted_line": bool(getattr(prop, "is_discounted_line", False)),
                            "is_premium_line": bool(getattr(prop, "is_premium_line", False)),
                            "line_discount": float(getattr(prop, "line_discount", 0.0) or 0.0),
                            "projection_source": getattr(prop, "projection_source", "") or "",
                            "auto_projected": bool(getattr(prop, "auto_projected", False)),
                            "actual": getattr(prop, "actual", None),
                            "final_result": getattr(prop, "final_result", "") or "",
                            "final_source": getattr(prop, "final_source", "") or "",
                            "final_status": getattr(prop, "final_status", "") or "",
                        }
                        for prop in props
                    ],
                })

            return rows

    @staticmethod
    def all() -> list[dict]:
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            entries = (
                session.query(EntryModel)
                .order_by(EntryModel.created_at.desc(), EntryModel.id.desc())
                .all()
            )
            props_by_entry = EntryRepository._props_by_entry(session, entries)

            rows: list[dict] = []
            for entry in entries:
                props = props_by_entry.get(entry.id, [])
                rows.append({
                    "id": entry.id,
                    "platform": entry.platform,
                    "average_confidence": entry.average_confidence,
                    "average_edge": entry.average_edge,
                    "grade": entry.grade,
                    "recommendation": entry.recommendation,
                    "wager": entry.wager or 0.0,
                    "multiplier": entry.multiplier or 1.0,
                    "payout_type": getattr(entry, "payout_type", "standard") or "standard",
                    "payout_table_snapshot": getattr(entry, "payout_table_snapshot", "") or "",
                    "expected_return": float(getattr(entry, "expected_return", 0.0) or 0.0),
                    "expected_value": float(getattr(entry, "expected_value", 0.0) or 0.0),
                    "potential_payout": entry.potential_payout or 0.0,
                    "profit": entry.profit or 0.0,
                    "status": entry.status,
                    "result": entry.result,
                    "entry_mode": getattr(entry, "entry_mode", "real") or "real",
                    "recommended_by_app": bool(getattr(entry, "recommended_by_app", False)),
                    "audit_snapshot": getattr(entry, "audit_snapshot", "") or "",
                    "placed_at": entry.placed_at,
                    "settled_at": entry.settled_at,
                    "created_at": entry.created_at,
                    "props": [
                        {
                            "player": prop.player_name,
                            "entry_prop_id": prop.id,
                            "player_identity_id": getattr(prop, "player_identity_id", None),
                            "player_provider": getattr(prop, "player_provider", "") or "",
                            "provider_player_id": getattr(prop, "provider_player_id", "") or "",
                            "team": prop.team,
                            "sport": prop.sport,
                            "stat": prop.stat,
                            "line": prop.line,
                            "projection": prop.projection,
                            "edge": prop.edge,
                            "confidence": prop.confidence,
                            "direction": prop.direction or "Over",
                            "platform": prop.platform,
                            "game": prop.game,
                            "game_time": getattr(prop, "game_time", "") or "",
                            "position": getattr(prop, "position", "") or "",
                            "baseline_line": getattr(prop, "baseline_line", None),
                            "standard_line": getattr(prop, "standard_line", None),
                            "line_offer_type": getattr(prop, "line_offer_type", "standard") or "standard",
                            "adjusted_line": bool(getattr(prop, "adjusted_line", False)),
                            "is_discounted_line": bool(getattr(prop, "is_discounted_line", False)),
                            "is_premium_line": bool(getattr(prop, "is_premium_line", False)),
                            "line_discount": float(getattr(prop, "line_discount", 0.0) or 0.0),
                            "projection_source": getattr(prop, "projection_source", "") or "",
                            "auto_projected": bool(getattr(prop, "auto_projected", False)),
                            "actual": getattr(prop, "actual", None),
                            "final_result": getattr(prop, "final_result", "") or "",
                            "final_source": getattr(prop, "final_source", "") or "",
                            "final_status": getattr(prop, "final_status", "") or "",
                        }
                        for prop in props
                    ],
                })

            return rows

    @staticmethod
    def _props_by_entry(session: Session, entries: list[EntryModel]) -> dict[int, list[EntryPropModel]]:
        entry_ids = [entry.id for entry in entries]
        if not entry_ids:
            return {}
        props = (
            session.query(EntryPropModel)
            .filter(EntryPropModel.entry_id.in_(entry_ids))
            .order_by(EntryPropModel.entry_id.asc(), EntryPropModel.id.asc())
            .all()
        )
        grouped: dict[int, list[EntryPropModel]] = defaultdict(list)
        for prop in props:
            grouped[prop.entry_id].append(prop)
        return dict(grouped)

    @staticmethod
    def get_pending(entry_id: int) -> dict | None:
        entries = EntryRepository.pending()
        return next((entry for entry in entries if entry["id"] == entry_id), None)

    @staticmethod
    def get_by_id(entry_id: int) -> dict | None:
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            entry = session.get(EntryModel, entry_id)
            return EntryRepository._entry_dict(session, entry) if entry is not None else None

    @staticmethod
    def payout_revision(entry: dict, legs: list[dict]) -> str:
        # Bind a return to the original card and the specific finals it was quoted for.
        fields = ("entry_prop_id", "player", "team", "game", "game_time", "stat", "line",
                  "direction", "actual", "result", "final_status")
        def value(leg: dict, key: str) -> object:
            raw = leg.get(key)
            return float(raw) if key in {"actual", "line"} and raw is not None else raw

        snapshot = [entry["id"], entry["platform"], entry.get("entry_mode", "real"), float(entry.get("wager", 0)),
                    entry.get("payout_type", "standard"), [[value(leg, k) for k in fields] for leg in legs]]
        return sha256(json.dumps(snapshot, separators=(",", ":")).encode()).hexdigest()

    @staticmethod
    def settle(
        entry_id: int,
        result: str,
        dnp_legs: int = 0,
        dnp_mode: str = "reduce",
        leg_results: list[dict] | None = None,
        correction_reason: str = "",
        settlement_basis: str = "",
        revised_return_cents: int | None = None,
        payout_revision: str = "",
    ) -> dict:
        EntryRepository._ensure_schema()
        if result not in {"Win", "Loss", "Push", "DNP"}:
            raise ValueError("Entry result must be Win, Loss, Push, or DNP.")

        with SessionLocal() as session:
            entry = session.get(EntryModel, entry_id, with_for_update=True)
            if entry is None:
                raise ValueError(f"Entry {entry_id} was not found.")
            was_settled = entry.status == "Settled"
            leg_count = (
                session.query(EntryPropModel)
                .filter(EntryPropModel.entry_id == entry.id)
                .count()
            )
            exact_schedule = None
            if (not leg_results and dnp_legs and result == "Win" and leg_count - dnp_legs >= 2
                    and dnp_mode != "refund"):
                raise PayoutConfirmationRequired()
            if leg_results and len(leg_results) != leg_count:
                raise ValueError("Every entry leg needs a final result before settlement.")
            if leg_results:
                try:
                    payout_snapshot = json.loads(entry.payout_table_snapshot or "{}")
                except (TypeError, ValueError):
                    payout_snapshot = {}
                if payout_snapshot.get("source") in {"exact_offer_snapshot", "user_entered_payout"}:
                    exact_schedule = payout_snapshot.get("payouts") or None
            revised = None
            if revised_return_cents is not None or (was_settled and leg_results):
                current = EntryRepository._entry_dict(session, entry)
                if not leg_results:
                    raise ValueError("Every leg must be final before confirming the payout.")
                revision = EntryRepository.payout_revision(current, leg_results)
                if revised_return_cents is not None:
                    if (entry.status != "Pending" or entry.entry_mode != "real" or not entry.wager
                            or entry.wager <= 0 or revision != payout_revision):
                        raise ValueError("This card changed. Refresh Track before confirming the payout.")
                    if type(revised_return_cents) is not int or not 0 <= revised_return_cents <= 100_000_000:
                        raise ValueError("Enter the total return in dollars and cents.")
                    if not any(leg.get("result") in {"DNP", "Push"} for leg in leg_results):
                        raise ValueError("This card does not need a revised payout.")
                    revised = {"return_cents": revised_return_cents, "revision": revision,
                               "confirmed_at": utc_now().isoformat(), "source": "user_confirmed_return"}
                    correction_reason = "Confirmed revised sportsbook return in Track."
                    settlement_basis = "user_confirmed_return"
                else:
                    try:
                        prior = json.loads(entry.audit_snapshot or "{}").get("revised_payout")
                    except (ValueError, TypeError, AttributeError):
                        prior = None
                    if (isinstance(prior, dict) and prior.get("revision") == revision
                            and type(prior.get("return_cents")) is int and 0 <= prior["return_cents"] <= 100_000_000):
                        revised = prior
            try:
                result, profit = EntryRepository._settlement_profit(
                    result,
                    entry.wager or 0.0,
                    entry.multiplier or 1.0,
                    leg_count,
                    dnp_legs,
                    dnp_mode,
                    platform=entry.platform,
                    payout_type=getattr(entry, "payout_type", "standard") or "standard",
                    leg_results=leg_results,
                    exact_schedule=exact_schedule,
                )
            except PayoutConfirmationRequired:
                if revised is None:
                    raise
                profit = (revised["return_cents"] - round(entry.wager * 100)) / 100
                result = "Win" if profit > 0 else "Loss" if profit < 0 else "Push"
            else:
                if revised_return_cents is not None:
                    raise ValueError("This card already has a known result. Refresh Track.")
            if EntryRepository._normalize_entry_mode(getattr(entry, "entry_mode", "real")) == "paper":
                profit = 0.0

            if correction_reason or (was_settled and entry.result != result):
                try:
                    audit = json.loads(entry.audit_snapshot or "{}")
                except (TypeError, ValueError):
                    audit = {"original_audit": entry.audit_snapshot or ""}
                if not isinstance(audit, dict):
                    audit = {"original_audit": audit}
                audit.setdefault("settlement_reconciliations", []).append({
                    "previous_result": entry.result,
                    "new_result": result,
                    "reason": correction_reason or "Rechecked settled entry against final leg results.",
                    "reconciled_at": utc_now().isoformat(),
                })
                if settlement_basis:
                    audit["settlement_basis"] = settlement_basis
                if revised_return_cents is not None:
                    audit["revised_payout"] = revised
                entry.audit_snapshot = json.dumps(audit)

            entry.status = "Settled"
            entry.result = result
            entry.profit = profit
            if not was_settled or entry.settled_at is None:
                entry.settled_at = utc_now()
            if leg_results:
                EntryRepository._store_leg_results(session, entry.id, leg_results)
            synced_entry = EntryRepository._entry_dict(session, entry)
            session.commit()

        EntryRepository._sync_entry_to_bet_history(synced_entry)
        return {
            "id": entry_id,
            "result": synced_entry["result"],
            "profit": synced_entry["profit"],
        }

    @staticmethod
    def reopen_for_settlement(entry_id: int, reason: str) -> None:
        """Return a prematurely settled entry to Pending without discarding final leg snapshots."""
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            entry = session.get(EntryModel, entry_id)
            if entry is None:
                raise ValueError(f"Entry {entry_id} was not found.")
            entry.status = "Pending"
            entry.result = ""
            entry.profit = 0.0
            entry.settled_at = None
            snapshot = {}
            try:
                snapshot = json.loads(entry.audit_snapshot or "{}")
            except (TypeError, ValueError):
                snapshot = {"original_audit": entry.audit_snapshot or ""}
            snapshot["settlement_reopened"] = {
                "reason": reason,
                "reopened_at": utc_now().isoformat(),
            }
            entry.audit_snapshot = json.dumps(snapshot)
            session.commit()

    @staticmethod
    def exclude_from_tracking(entry_id: int, reason: str) -> None:
        """Preserve an ungradable legacy paper entry without keeping it pending."""
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            entry = session.get(EntryModel, entry_id)
            if entry is None:
                raise ValueError(f"Entry {entry_id} was not found.")
            entry.status = "Excluded"
            entry.result = "Unverifiable"
            entry.profit = 0.0
            entry.settled_at = utc_now()
            snapshot = {}
            try:
                snapshot = json.loads(entry.audit_snapshot or "{}")
            except (TypeError, ValueError):
                snapshot = {"original_audit": entry.audit_snapshot or ""}
            snapshot["tracking_exclusion"] = {
                "reason": reason,
                "excluded_at": utc_now().isoformat(),
            }
            entry.audit_snapshot = json.dumps(snapshot)
            session.commit()

    @staticmethod
    def sync_settled_to_bet_history() -> dict:
        EntryRepository._ensure_schema()
        synced = 0
        with SessionLocal() as session:
            entries = (
                session.query(EntryModel)
                .filter(EntryModel.status == "Settled")
                .all()
            )
            payloads = [EntryRepository._entry_dict(session, entry) for entry in entries]

        for entry in payloads:
            EntryRepository._sync_entry_to_bet_history(entry)
            synced += 1

        return {"synced": synced}

    @staticmethod
    def store_settled_leg_results(entry_id: int, leg_results: list[dict]) -> None:
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            EntryRepository._store_leg_results(session, entry_id, leg_results)
            session.commit()

    @staticmethod
    def store_partial_leg_results(entry_id: int, leg_results: list[dict]) -> None:
        """Persist confirmed legs without treating unresolved legs as outcomes."""
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            EntryRepository._store_leg_results(session, entry_id, leg_results, resolved_only=True)
            session.commit()

    @staticmethod
    def settlement_revision() -> tuple:
        """A cheap cache key for new cards and newly settled or regraded legs."""
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            entries = session.query(func.count(EntryModel.id), func.max(EntryModel.settled_at)).one()
            predictions = session.query(
                func.count(PredictionRecordModel.settled_at), func.max(PredictionRecordModel.settled_at),
            ).one()
            return (*entries, *predictions)

    @staticmethod
    def settlement_summary_counts() -> dict[str, int]:
        """Aggregate compact settlement metrics without loading historical cards."""
        EntryRepository._ensure_schema()
        prop = EntryPropModel
        with SessionLocal() as session:
            completed = session.query(func.count(EntryModel.id)).filter_by(status="Settled").scalar()
            unknown, verified = session.query(
                func.count().filter(or_(prop.final_result.is_(None), prop.final_result == ""), prop.actual.is_(None)),
                func.count().filter(prop.final_source.notin_(("", "projection_estimate", "unmatched"))),
            ).select_from(prop).join(EntryModel, EntryModel.id == prop.entry_id).filter(EntryModel.status == "Settled").one()
            return {"completed_entries": int(completed or 0), "unknown_legs": int(unknown), "verified_legs": int(verified)}

    @staticmethod
    def recent_settled_with_unresolved_legs(since: datetime, limit: int = 40) -> list[dict]:
        EntryRepository._ensure_schema()
        prop = EntryPropModel
        unresolved = select(prop.id).where(
            prop.entry_id == EntryModel.id,
            or_(prop.final_status.is_(None), ~prop.final_status.in_(("played", "dnp")),
                (prop.final_status == "played") & prop.actual.is_(None),
                prop.final_source.is_(None), prop.final_source.in_(("", "unmatched", "projection_estimate"))),
        ).exists()
        with SessionLocal() as session:
            rows = session.query(EntryModel).filter(
                EntryModel.status == "Settled", EntryModel.settled_at >= since, unresolved,
            ).order_by(EntryModel.settled_at.desc(), EntryModel.id.desc()).limit(limit).all()
            return [EntryRepository._entry_dict(session, row) for row in rows]

    @staticmethod
    def backfill_game_times(
        game_times: list[dict],
        pending_only: bool = False,
        overwrite: bool = False,
    ) -> dict:
        """Attach missing game start times to entry legs from provider scoreboard rows."""
        EntryRepository._ensure_schema()
        indexed = EntryRepository._index_game_times(game_times)
        if not indexed.get("records"):
            return {"updated": 0, "candidates": 0}

        updated = 0
        repairs = []
        with SessionLocal() as session:
            query = session.query(EntryPropModel, EntryModel).join(
                EntryModel,
                EntryPropModel.entry_id == EntryModel.id,
            )
            if pending_only:
                query = query.filter(EntryModel.status == "Pending")
            if not overwrite:
                query = query.filter((EntryPropModel.game_time.is_(None)) | (EntryPropModel.game_time == ""))

            for prop, entry in query.all():
                if prop.offer_snapshot_id or (prop.provider_offer_id and prop.game_time):
                    # Provider IDs and official schedule IDs are not interchangeable.
                    # A generic team/matchup search cannot retarget an exact offer.
                    continue
                game_time = EntryRepository._matching_game_time(prop, indexed, getattr(entry, "placed_at", None))
                if not game_time or prop.game_time == game_time:
                    continue
                previous_game_time = prop.game_time or ""
                prop.game_time = game_time
                updated += 1
                repairs.append({
                    "entry_id": entry.id,
                    "prop_id": prop.id,
                    "player": prop.player_name,
                    "game": prop.game,
                    "previous_game_time": previous_game_time,
                    "game_time": game_time,
                })

            session.commit()

        return {
            "updated": updated,
            "candidates": len(indexed.get("records", [])),
            "repairs": repairs,
        }

    @staticmethod
    def classify_missing_economics(default_wager: float = DEFAULT_WAGER) -> dict:
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            entries = (
                session.query(EntryModel)
                .filter(EntryModel.status.in_(("Pending", "Settled")))
                .all()
            )
            updated = 0
            pending = 0
            settled = 0

            for entry in entries:
                if EntryRepository._normalize_entry_mode(getattr(entry, "entry_mode", "real")) == "paper":
                    continue
                missing_wager = not entry.wager or entry.wager <= 0
                missing_multiplier = not entry.multiplier or entry.multiplier <= 1
                if not missing_wager and not missing_multiplier:
                    continue

                leg_count = (
                    session.query(EntryPropModel)
                    .filter(EntryPropModel.entry_id == entry.id)
                    .count()
                )
                entry.wager = round(float(default_wager), 2) if missing_wager else entry.wager
                entry.multiplier = (
                    EntryRepository._default_multiplier_for_legs(leg_count, entry.platform)
                    if missing_multiplier
                    else entry.multiplier
                )
                entry.potential_payout = round((entry.wager or 0.0) * (entry.multiplier or 1.0), 2)
                if entry.status == "Settled":
                    entry.profit = EntryRepository._profit_for_result(
                        entry.result,
                        entry.wager or 0.0,
                        entry.multiplier or 1.0,
                    )
                    settled += 1
                else:
                    pending += 1
                updated += 1

            session.commit()
            return {
                "updated": updated,
                "pending": pending,
                "settled": settled,
                "default_wager": round(float(default_wager), 2),
            }

    @staticmethod
    def financial_stats(entries: list[dict] | None = None) -> dict:
        """Build entry totals from an optional already-loaded entry ledger."""
        if entries is None:
            entries = EntryRepository.all()
        active = [entry for entry in entries if entry["status"] in {"Pending", "Settled"}]
        real_active = [entry for entry in active if not EntryRepository._is_paper(entry)]
        paper_active = [entry for entry in active if EntryRepository._is_paper(entry)]
        settled = [entry for entry in real_active if entry["status"] == "Settled"]
        pending = [entry for entry in real_active if entry["status"] == "Pending"]
        paper_settled = [entry for entry in paper_active if entry["status"] == "Settled"]
        paper_pending = [entry for entry in paper_active if entry["status"] == "Pending"]
        wins = sum(1 for entry in settled if entry["result"] == "Win")
        losses = sum(1 for entry in settled if entry["result"] == "Loss")
        pushes = sum(1 for entry in settled if entry["result"] == "Push")
        total_wagered = sum(entry["wager"] for entry in real_active)
        settled_profit = sum(entry["profit"] for entry in settled)
        pending_exposure = sum(entry["wager"] for entry in pending)
        return {
            "wins": wins,
            "losses": losses,
            "pushes": pushes,
            "profit": round(settled_profit, 2),
            "wagered": round(total_wagered, 2),
            "pending_exposure": round(pending_exposure, 2),
            "roi": round((settled_profit / total_wagered * 100) if total_wagered else 0.0, 2),
            "recommendation_accuracy": EntryRepository._recommendation_accuracy(active),
            "paper": EntryRepository._paper_stats(paper_active, paper_settled, paper_pending),
            "by_result": EntryRepository._group_by_result(settled),
            "by_grade": EntryRepository._group_by_key(settled, lambda entry: entry.get("grade") or "Ungraded"),
            "by_sport": EntryRepository._group_by_key(settled, EntryRepository._primary_sport),
            "by_stat": EntryRepository._group_by_key(settled, EntryRepository._primary_stat),
            "by_platform": EntryRepository._group_by_key(settled, lambda entry: entry.get("platform") or "Unknown"),
            "platform_profitability": EntryRepository._ranked_groups(
                EntryRepository._group_by_key(settled, lambda entry: entry.get("platform") or "Unknown")
            ),
        }

    @staticmethod
    def yesterday_winning_props() -> dict:
        """Return distinct verified winning legs from yesterday's Eastern game slate."""
        day = datetime.now(ZoneInfo("America/New_York")).date() - timedelta(days=1)
        EntryRepository._ensure_schema()
        with SessionLocal() as session:
            rows = (
                session.query(EntryPropModel)
                .filter(EntryPropModel.final_result == "Win")
                .filter(EntryPropModel.final_source.isnot(None))
                .filter(EntryPropModel.final_source != "")
                .filter(EntryPropModel.final_source != "projection_estimate")
                .filter(EntryPropModel.game_time >= day.isoformat())
                .filter(EntryPropModel.game_time < (day + timedelta(days=2)).isoformat())
                .order_by(EntryPropModel.sport, EntryPropModel.player_name, EntryPropModel.stat)
                .limit(2000)
                .all()
            )
            sports: dict[str, dict[tuple, dict]] = defaultdict(dict)
            for row in rows:
                try:
                    game_time = datetime.fromisoformat(str(row.game_time).replace("Z", "+00:00"))
                except ValueError:
                    continue
                if game_time.tzinfo is None or game_time.astimezone(ZoneInfo("America/New_York")).date() != day:
                    continue
                sport = str(row.sport or "Unknown").upper()
                key = (row.player_name, row.stat, row.direction, row.line, row.platform, row.game_time)
                if key in sports[sport]:
                    sports[sport][key]["entries"] += 1
                    continue
                sports[sport][key] = {
                    "player": row.player_name, "stat": row.stat, "direction": row.direction,
                    "line": row.line, "actual": row.actual, "platform": row.platform,
                    "game": row.game, "game_time": row.game_time,
                    "final_source": row.final_source, "entries": 1,
                }
        return {
            "date": day.isoformat(),
            "sports": [{"sport": sport, "props": list(props.values())} for sport, props in sorted(sports.items())],
            "truncated": len(rows) >= 2000,
        }

    @staticmethod
    def _recommendation_accuracy(entries: list[dict]) -> dict:
        evaluated = [(entry, EntryRepository._evaluated_card_probability(entry)) for entry in entries]
        all_scored = [entry for entry, probability in evaluated if probability is not None]
        qualified = [entry for entry, probability in evaluated if probability is not None and probability >= 60.0]
        high_score = [entry for entry in entries if (EntryRepository._evaluated_card_score(entry) or 0) >= 90.0]
        bounded_scores = defaultdict(list)
        for entry in high_score:
            if (EntryRepository._evaluated_card_score(entry) or 0) > 100:
                continue
            audit = entry.get("audit_snapshot") or {}
            if isinstance(audit, str):
                audit = json.loads(audit)
            version = audit.get("score_version")
            if not version:
                family = "Generator rank" if audit.get("source") == "auto_paper_calibration" else "Saved card score"
                version = f"{family} · {audit.get('model_version') or 'unversioned'}"
            bounded_scores[str(version)].append(entry)

        def cohort(rows: list[dict]) -> dict:
            settled = [entry for entry in rows if entry.get("status") == "Settled"]
            wins = sum(1 for entry in settled if entry.get("result") == "Win")
            losses = sum(1 for entry in settled if entry.get("result") == "Loss")
            decisions = wins + losses
            return {
                "accuracy": round((wins / decisions * 100) if decisions else 0.0, 1),
                "wins": wins,
                "losses": losses,
                "pushes": sum(1 for entry in settled if entry.get("result") == "Push"),
                "pending": sum(1 for entry in rows if entry.get("status") == "Pending"),
                "tracked": len(rows),
                "settled": len(settled),
                "decisions": decisions,
            }

        recommendations, samples, builder = [], [], []
        for entry in entries:
            audit = entry.get("audit_snapshot") or {}
            if isinstance(audit, str):
                try:
                    audit = json.loads(audit)
                except ValueError:
                    audit = {}
            if not isinstance(audit, dict):
                audit = {}
            if audit.get("source") == "auto_paper_calibration":
                samples.append(entry)
            elif entry.get("recommended_by_app") is True:
                recommendations.append(entry)
            elif EntryRepository._evaluated_card_probability(entry) is not None:
                builder.append(entry)

        def reviewed_high(rows):
            return cohort([r for r in rows if (EntryRepository._reviewed_card_score(r) or 0) >= 90])

        return {
            **cohort(qualified),
            "recommendations": cohort(recommendations),
            "calibration_samples": cohort(samples),
            "builder_cards": cohort(builder),
            "reviewed_high_recommendations": reviewed_high(recommendations),
            "reviewed_high_samples": reviewed_high(samples),
            "recommendation_standard_lines": standard_line_accuracy(recommendations),
            "sample_standard_lines": standard_line_accuracy(samples),
            "recommendation_outcomes": audit_card_outcomes([
                (r, probability) for r in recommendations
                if (probability := EntryRepository._evaluated_card_probability(r)) is not None
            ]),
            "all_evaluated": cohort(all_scored),
            "standard_lines": standard_line_accuracy(entries),
            "high_edgeiq_score": cohort(high_score),
            "high_score_by_version": {version: cohort(rows) for version, rows in sorted(bounded_scores.items())},
            "high_score_out_of_scale": cohort([entry for entry in high_score if (EntryRepository._evaluated_card_score(entry) or 0) > 100]),
            "outcome_audit": audit_card_outcomes([(entry, probability) for entry, probability in evaluated if probability is not None]),
            "minimum_card_probability": 60.0,
            "calibration_only": sum(1 for _, probability in evaluated if probability is not None and probability < 60.0),
            "probability_unavailable": sum(1 for _, probability in evaluated if probability is None),
        }

    @staticmethod
    def _reviewed_card_score(entry: dict) -> float | None:
        audit = entry.get("audit_snapshot") or {}
        if isinstance(audit, str):
            try:
                audit = json.loads(audit)
            except ValueError:
                return None
        if not isinstance(audit, dict) or audit.get("score_version") != "entry-analysis-100-v1":
            return None
        value = EntryRepository._evaluated_card_score(entry)
        return value if value is not None and 0 <= value <= 100 else None

    @staticmethod
    def _evaluated_card_score(entry: dict) -> float | None:
        audit = entry.get("audit_snapshot") or {}
        if isinstance(audit, str):
            try:
                audit = json.loads(audit)
            except (TypeError, ValueError):
                return None
        if not isinstance(audit, dict):
            return None
        analysis = audit.get("analysis")
        for record in (audit.get("recommendation"), analysis.get("recommendation") if isinstance(analysis, dict) else None):
            if not isinstance(record, dict):
                continue
            try:
                score = float(record.get("score"))
            except (TypeError, ValueError):
                continue
            if math.isfinite(score) and score >= 0:
                return score
        return None

    @staticmethod
    def _evaluated_card_probability(entry: dict) -> float | None:
        audit = entry.get("audit_snapshot") or {}
        if isinstance(audit, str):
            try:
                audit = json.loads(audit)
            except (TypeError, ValueError):
                return None
        if not isinstance(audit, dict):
            return None
        for key in ("model_payout_analysis", "payout_analysis"):
            analysis = audit.get(key)
            if not isinstance(analysis, dict) or analysis.get("all_hit_probability") in (None, ""):
                continue
            try:
                probability = float(analysis["all_hit_probability"])
            except (TypeError, ValueError):
                continue
            if math.isfinite(probability) and 0.0 <= probability <= 100.0:
                return probability
        return None

    @staticmethod
    def _paper_stats(active: list[dict], settled: list[dict], pending: list[dict]) -> dict:
        decisions = [entry for entry in settled if entry.get("result") in {"Win", "Loss"}]
        wins = sum(1 for entry in decisions if entry.get("result") == "Win")
        losses = sum(1 for entry in decisions if entry.get("result") == "Loss")
        pushes = sum(1 for entry in settled if entry.get("result") == "Push")
        average_leg_confidence = (
            sum(float(entry.get("average_confidence") or 0.0) for entry in decisions) / len(decisions)
            if decisions
            else 0.0
        )
        card_probabilities = [EntryRepository._joint_probability(entry) for entry in decisions]
        avg_confidence = sum(card_probabilities) / len(card_probabilities) if card_probabilities else 0.0
        actual = (wins / len(decisions) * 100) if decisions else 0.0
        return {
            "active": len(active),
            "pending": len(pending),
            "settled": len(settled),
            "decisions": len(decisions),
            "wins": wins,
            "losses": losses,
            "pushes": pushes,
            "accuracy": round(actual, 1),
            "average_confidence": round(avg_confidence, 1),
            "average_card_probability": round(avg_confidence, 1),
            "average_leg_confidence": round(average_leg_confidence, 1),
            "calibration_edge": round(actual - avg_confidence, 1) if decisions else 0.0,
        }

    @staticmethod
    def _joint_probability(entry: dict) -> float:
        probability = 1.0
        legs = 0
        for prop in entry.get("props") or []:
            confidence = prop.get("confidence")
            if confidence in (None, ""):
                continue
            probability *= max(0.01, min(0.99, float(confidence) / 100.0))
            legs += 1
        if legs:
            return probability * 100.0
        return max(0.0, min(100.0, float(entry.get("average_confidence") or 0.0)))

    @staticmethod
    def _profit_for_result(result: str, wager: float, multiplier: float) -> float:
        if result == "Win":
            return round((wager * multiplier) - wager, 2)
        if result == "Loss":
            return round(-wager, 2)
        return 0.0

    @staticmethod
    def _normalize_entry_mode(entry_mode: str) -> str:
        return "paper" if str(entry_mode or "").strip().lower() == "paper" else "real"

    @staticmethod
    def _is_paper(entry: dict) -> bool:
        return EntryRepository._normalize_entry_mode(entry.get("entry_mode", "real")) == "paper"

    @staticmethod
    def _sync_entry_to_bet_history(entry: dict) -> None:
        from repository.bet_repository import BetRepository

        if entry.get("status") != "Settled" or entry.get("result") not in {"Win", "Loss", "Push", "DNP"}:
            return
        BetRepository().save_entry_result(entry)

    @staticmethod
    def _index_game_times(game_times: list[dict]) -> dict[str, list[dict]]:
        records: list[dict] = []
        for row in game_times:
            sport = str(row.get("sport") or "").upper()
            game_time = str(row.get("game_time") or "").strip()
            if not sport or not game_time:
                continue
            parts = EntryRepository._game_parts(row.get("game", ""))
            if not parts:
                continue
            records.append({
                "sport": sport,
                "game_time": game_time,
                "parts": set(parts),
                "starts_at": EntryRepository._parse_game_time(game_time),
            })
        return {"records": records}

    @staticmethod
    def _matching_game_time(
        prop: EntryPropModel,
        indexed: dict[str, list[dict]],
        placed_at: datetime | None = None,
    ) -> str:
        sport = str(getattr(prop, "sport", "") or "").upper()
        team = EntryRepository._game_token(getattr(prop, "team", ""))
        game_parts = EntryRepository._game_parts(getattr(prop, "game", ""))

        if team and game_parts:
            matched = EntryRepository._best_game_time(indexed["records"], sport, {team, *game_parts}, placed_at)
            if matched:
                return matched

        if len(game_parts) >= 2:
            matched = EntryRepository._best_game_time(indexed["records"], sport, set(game_parts), placed_at)
            if matched:
                return matched

        if team:
            matched = EntryRepository._best_game_time(indexed["records"], sport, {team}, placed_at, require_unique=True)
            if matched:
                return matched
        return ""

    @staticmethod
    def _game_lookup_tokens(value: object) -> list[str]:
        text = str(value or "").upper().strip()
        if not text:
            return []
        normalized = text.replace(" VS ", "@").replace(" V ", "@").replace(" AT ", "@")
        raw_parts = [part for part in re.split(r"[@/\-\s]+", normalized) if part]
        tokens = [EntryRepository._game_token(normalized)]
        tokens.extend(EntryRepository._game_token(part) for part in raw_parts)
        return [token for index, token in enumerate(tokens) if token and token not in tokens[:index]]

    @staticmethod
    def _game_token(value: object) -> str:
        text = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
        return EntryRepository.TEAM_ALIASES.get(text, text)

    @staticmethod
    def _game_parts(value: object) -> list[str]:
        text = str(value or "").upper().strip()
        if not text:
            return []
        normalized = text.replace(" VS ", "@").replace(" V ", "@").replace(" AT ", "@")
        parts = [EntryRepository._game_token(part) for part in re.split(r"[@/\-\s]+", normalized) if part]
        return [part for index, part in enumerate(parts) if part and part not in parts[:index]]

    @staticmethod
    def _best_game_time(
        records: list[dict],
        sport: str,
        required_parts: set[str],
        placed_at: datetime | None,
        require_unique: bool = False,
    ) -> str:
        candidates = [
            record
            for record in records
            if record["sport"] == sport and required_parts.issubset(record["parts"])
        ]
        if not candidates:
            return ""
        placed = EntryRepository._aware_datetime(placed_at)
        if placed is not None:
            future = [
                candidate
                for candidate in candidates
                if candidate.get("starts_at") is not None and candidate["starts_at"] >= placed
            ]
            if not future:
                return ""
            candidates = future
        if require_unique and len(candidates) != 1:
            return ""
        candidates.sort(key=lambda candidate: candidate.get("starts_at") or datetime.max.replace(tzinfo=UTC))
        return str(candidates[0].get("game_time") or "")

    @staticmethod
    def _parse_game_time(value: object) -> datetime | None:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
        return EntryRepository._aware_datetime(parsed)

    @staticmethod
    def _aware_datetime(value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @staticmethod
    def _store_leg_results(
        session: Session,
        entry_id: int,
        leg_results: list[dict],
        resolved_only: bool = False,
    ) -> None:
        props = (
            session.query(EntryPropModel)
            .filter(EntryPropModel.entry_id == entry_id)
            .order_by(EntryPropModel.id.asc())
            .all()
        )
        for prop_model, result in zip(props, leg_results, strict=False):
            incoming_result = str(result.get("result") or "")
            incoming_actual = result.get("actual")
            incoming_status = str(result.get("final_status") or result.get("status") or "").lower()
            incoming_resolved = (
                incoming_result in {"Win", "Loss", "Push", "DNP"}
                and (incoming_actual is not None or incoming_status == "dnp")
            )
            if resolved_only and not incoming_resolved:
                continue
            existing_verified = (
                getattr(prop_model, "actual", None) is not None
                and str(getattr(prop_model, "final_status", "") or "").lower() in {"played", "dnp"}
                and str(getattr(prop_model, "final_source", "") or "") != "projection_estimate"
            )
            if existing_verified and not incoming_resolved:
                continue
            if incoming_actual is None and getattr(prop_model, "actual", None) is not None:
                continue
            prop_model.actual = float(incoming_actual) if incoming_actual is not None else None
            prop_model.final_result = incoming_result
            prop_model.final_source = str(result.get("source") or "")
            prop_model.final_status = str(result.get("final_status") or result.get("status") or "")
            PredictionLedgerRepository.settle(session, prop_model)

    @staticmethod
    def _entry_dict(session: Session, entry: EntryModel, props: list[EntryPropModel] | None = None) -> dict:
        if props is None:
            props = (
                session.query(EntryPropModel)
                .filter(EntryPropModel.entry_id == entry.id)
                .order_by(EntryPropModel.id.asc())
                .all()
            )
        return {
            "id": entry.id,
            "platform": entry.platform,
            "average_confidence": entry.average_confidence,
            "average_edge": entry.average_edge,
            "grade": entry.grade,
            "recommendation": entry.recommendation,
            "wager": entry.wager or 0.0,
            "multiplier": entry.multiplier or 1.0,
            "payout_type": getattr(entry, "payout_type", "standard") or "standard",
            "payout_table_snapshot": getattr(entry, "payout_table_snapshot", "") or "",
            "expected_return": float(getattr(entry, "expected_return", 0.0) or 0.0),
            "expected_value": float(getattr(entry, "expected_value", 0.0) or 0.0),
            "potential_payout": entry.potential_payout or 0.0,
            "profit": entry.profit or 0.0,
            "status": entry.status,
            "result": entry.result,
            "entry_mode": getattr(entry, "entry_mode", "real") or "real",
            "recommended_by_app": bool(getattr(entry, "recommended_by_app", False)),
            "audit_snapshot": getattr(entry, "audit_snapshot", "") or "",
            "placed_at": entry.placed_at,
            "settled_at": entry.settled_at,
            "created_at": entry.created_at,
            "props": [
                {
                    "player": prop.player_name,
                    "entry_prop_id": prop.id,
                    "player_identity_id": getattr(prop, "player_identity_id", None),
                    "player_provider": getattr(prop, "player_provider", "") or "",
                    "provider_player_id": getattr(prop, "provider_player_id", "") or "",
                    "provider_event_id": getattr(prop, "provider_event_id", "") or "",
                    "provider_offer_id": getattr(prop, "provider_offer_id", "") or "",
                    "offer_snapshot_id": getattr(prop, "offer_snapshot_id", "") or "",
                    "recommendation_snapshot_id": getattr(prop, "recommendation_snapshot_id", "") or "",
                    "leg_recommendation_snapshot_id": getattr(prop, "leg_recommendation_snapshot_id", "") or "",
                    "team": prop.team,
                    "sport": prop.sport,
                    "stat": prop.stat,
                    "line": prop.line,
                    "projection": prop.projection,
                    "edge": prop.edge,
                    "confidence": prop.confidence,
                    "direction": prop.direction or "Over",
                    "platform": prop.platform,
                    "game": prop.game,
                    "game_time": getattr(prop, "game_time", "") or "",
                    "position": getattr(prop, "position", "") or "",
                    "baseline_line": getattr(prop, "baseline_line", None),
                    "standard_line": getattr(prop, "standard_line", None),
                    "line_offer_type": getattr(prop, "line_offer_type", "standard") or "standard",
                    "adjusted_line": bool(getattr(prop, "adjusted_line", False)),
                    "is_discounted_line": bool(getattr(prop, "is_discounted_line", False)),
                    "is_premium_line": bool(getattr(prop, "is_premium_line", False)),
                    "line_discount": float(getattr(prop, "line_discount", 0.0) or 0.0),
                    "projection_source": getattr(prop, "projection_source", "") or "",
                    "auto_projected": bool(getattr(prop, "auto_projected", False)),
                    "actual": getattr(prop, "actual", None),
                    "final_result": getattr(prop, "final_result", "") or "",
                    "final_source": getattr(prop, "final_source", "") or "",
                    "final_status": getattr(prop, "final_status", "") or "",
                }
                for prop in props
            ],
        }

    @staticmethod
    def _settlement_profit(
        result: str,
        wager: float,
        multiplier: float,
        leg_count: int,
        dnp_legs: int = 0,
        dnp_mode: str = "reduce",
        platform: str = "PrizePicks",
        payout_type: str = "standard",
        leg_results: list[dict] | None = None,
        exact_schedule: dict[str, float] | dict[int, float] | None = None,
    ) -> tuple[str, float]:
        if leg_results and (
            len(leg_results) != leg_count
            or any(str(leg.get("result") or "") not in {"Win", "Loss", "Push", "DNP"} for leg in leg_results)
        ):
            raise ValueError("Every entry leg needs a verified final result before settlement.")
        if leg_results and len(leg_results) == leg_count and all(leg.get("result") == "Win" for leg in leg_results):
            result = "Win"
        if leg_results and any(leg["result"] in {"DNP", "Push"} for leg in leg_results):
            try:
                returned = settlement_return_multiplier(platform, payout_type, leg_results)
            except PayoutConfirmationRequired:
                # A paper Power card can record an all-hit outcome without assigning a payout.
                if (not wager and platform.strip().lower() == "prizepicks" and payout_type == "standard"
                        and all(leg["result"] == "Win" for leg in leg_results if leg["result"] not in {"DNP", "Push"})):
                    return "Win", 0.0
                raise
            return ("Push", 0.0) if returned == 1.0 else ("Loss", -wager)
        if payout_type == "flex" and leg_results:
            returned = settlement_return_multiplier(
                platform,
                payout_type,
                leg_results,
                displayed_multiplier=multiplier,
                exact_schedule=exact_schedule,
            )
            profit = round(wager * (returned - 1.0), 2)
            settled_result = "Win" if returned > 1.0 else "Push" if returned == 1.0 else "Loss"
            return settled_result, profit
        push_legs = 0
        if leg_results and len(leg_results) == leg_count:
            push_legs = sum(leg.get("result") == "Push" for leg in leg_results)
            active = [leg for leg in leg_results if leg.get("result") not in {"DNP", "Push"}]
            if len(active) < 2:
                return "Push", 0.0
            if all(leg.get("result") in {"Win", "Loss"} for leg in active):
                result = "Loss" if any(leg.get("result") == "Loss" for leg in active) else "Win"
        dnp_legs = max(0, min(int(dnp_legs or 0), int(leg_count or 0)))
        if result == "DNP":
            return "Push", 0.0
        if (dnp_legs <= 0 or dnp_mode == "ignore") and push_legs <= 0:
            return result, EntryRepository._profit_for_result(result, wager, multiplier)
        if dnp_mode == "refund" and dnp_legs:
            return "Push", 0.0
        remaining_legs = max(0, int(leg_count or 0) - (0 if dnp_mode == "ignore" else dnp_legs) - push_legs)
        if remaining_legs <= 1:
            return "Push", 0.0
        adjusted_multiplier = EntryRepository._default_multiplier_for_legs(remaining_legs, platform)
        return result, EntryRepository._profit_for_result(result, wager, adjusted_multiplier)

    @staticmethod
    def _default_multiplier_for_legs(leg_count: int, platform: str = "PrizePicks") -> float:
        schedule = payout_schedule(platform, "standard", leg_count)
        return float(schedule.get(leg_count) or EntryRepository.DEFAULT_MULTIPLIERS.get(leg_count, 3.0))

    @staticmethod
    def _group_by_result(entries: list[dict]) -> dict[str, dict]:
        return EntryRepository._group_by_key(entries, lambda entry: entry.get("result") or "Unknown")

    @staticmethod
    def _primary_sport(entry: dict) -> str:
        props = entry.get("props") or []
        return props[0].get("sport") if props else "Unknown"

    @staticmethod
    def _primary_stat(entry: dict) -> str:
        props = entry.get("props") or []
        stats = [str(prop.get("stat") or "").strip() for prop in props]
        stats = [stat for stat in stats if stat]
        if not stats:
            return "Unknown"
        counts = {stat: stats.count(stat) for stat in set(stats)}
        return sorted(counts, key=lambda stat: (-counts[stat], stat))[0]

    @staticmethod
    def _group_by_key(entries: list[dict], key) -> dict[str, dict]:
        groups: dict[str, dict] = {}
        for entry in entries:
            name = key(entry) or "Unknown"
            group = groups.setdefault(
                name,
                {"entries": 0, "wins": 0, "losses": 0, "pushes": 0, "profit": 0.0, "wagered": 0.0},
            )
            group["entries"] += 1
            group["profit"] += entry.get("profit", 0.0)
            group["wagered"] += entry.get("wager", 0.0)
            if entry.get("result") == "Win":
                group["wins"] += 1
            elif entry.get("result") == "Loss":
                group["losses"] += 1
            elif entry.get("result") == "Push":
                group["pushes"] += 1

        for group in groups.values():
            decisions = group["wins"] + group["losses"]
            group["profit"] = round(group["profit"], 2)
            group["wagered"] = round(group["wagered"], 2)
            group["roi"] = round((group["profit"] / group["wagered"] * 100) if group["wagered"] else 0.0, 2)
            group["win_pct"] = round((group["wins"] / decisions * 100) if decisions else 0.0, 1)
        return groups

    @staticmethod
    def _ranked_groups(groups: dict[str, dict]) -> list[dict]:
        rows = [{"platform": name, **stats} for name, stats in groups.items()]
        rows.sort(key=lambda row: (row["profit"], row["roi"], row["wins"]), reverse=True)
        for index, row in enumerate(rows, start=1):
            row["rank"] = index
        return rows
