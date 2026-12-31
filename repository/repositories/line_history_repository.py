from __future__ import annotations

from sqlalchemy import func, tuple_

from repository.database import SessionLocal
from repository.models.prop_line_history_model import PropLineHistoryModel
from utils.entity_normalization import canonical_matchup_key, canonical_person_key
from utils.stat_normalization import canonical_stat_label, stat_alias_labels


def _stat_key(value: object) -> str:
    return canonical_stat_label(str(value or "")).strip().lower()


class LineHistoryRepository:

    @staticmethod
    def get_histories(requests: list[dict]) -> dict[tuple[str, str, str, str, str], list[dict]]:
        """Load line histories for many props with one database checkout."""
        if not requests:
            return {}
        requested_triples = {
            (
                str(row.get("player", "")).strip(),
                str(row.get("stat", "")).strip(),
                str(row.get("platform", "")).strip(),
            )
            for row in requests
            if row.get("player") and row.get("stat") and row.get("platform")
        }
        requested_keys = {
            (
                canonical_person_key(row.get("player")),
                _stat_key(row.get("stat")),
                str(row.get("platform", "")).strip(),
                canonical_matchup_key(row.get("game")),
                str(row.get("line_offer_type") or "standard").strip().lower(),
            )
            for row in requests
        }
        histories = {key: [] for key in requested_keys}
        with SessionLocal() as session:
            rows = []
            triples = sorted(requested_triples)
            # SQLite has a bounded parameter count. Exact triples avoid the
            # enormous player x stat x platform cross-product produced by
            # three independent IN clauses while preserving the same matches.
            for offset in range(0, len(triples), 250):
                rows.extend(
                    session.query(
                        PropLineHistoryModel.id, PropLineHistoryModel.player, PropLineHistoryModel.stat,
                        PropLineHistoryModel.platform, PropLineHistoryModel.line, PropLineHistoryModel.game,
                        PropLineHistoryModel.game_time, PropLineHistoryModel.line_offer_type,
                        PropLineHistoryModel.recorded_at,
                    )
                    .filter(
                        tuple_(
                            PropLineHistoryModel.player,
                            PropLineHistoryModel.stat,
                            PropLineHistoryModel.platform,
                        ).in_(triples[offset:offset + 250])
                    )
                    .order_by(PropLineHistoryModel.recorded_at.asc(), PropLineHistoryModel.id.asc())
                    .all()
                )
            rows.sort(key=lambda row: (row.recorded_at, row.id))
            for row in rows:
                key = (
                    canonical_person_key(row.player),
                    _stat_key(row.stat),
                    row.platform,
                    canonical_matchup_key(getattr(row, "game", "")),
                    str(getattr(row, "line_offer_type", "standard") or "standard").lower(),
                )
                if key not in histories:
                    continue
                histories[key].append({
                    "line": row.line,
                    "recorded_at": row.recorded_at,
                    "game": getattr(row, "game", "") or "",
                    "game_time": getattr(row, "game_time", "") or "",
                    "line_offer_type": getattr(row, "line_offer_type", "standard") or "standard",
                })
        return histories

    @staticmethod
    def record(player: str, stat: str, platform: str, line: float) -> None:
        """Save a line snapshot if it differs from the most recent stored value."""
        with SessionLocal() as session:
            rows = (
                session.query(PropLineHistoryModel)
                .filter_by(stat=stat, platform=platform)
                .order_by(PropLineHistoryModel.recorded_at.desc())
                .limit(200)
                .all()
            )
            player_key = canonical_person_key(player)
            last = next((row for row in rows if canonical_person_key(row.player) == player_key), None)
            # Only write if value changed (avoids duplicate rows on each refresh)
            if last is None or last.line != line:
                session.add(PropLineHistoryModel(
                    player=player, stat=stat, platform=platform, line=line,
                    game="", game_time="", line_offer_type="standard",
                ))
                session.commit()

    @staticmethod
    def record_many(lines: list[dict], *, force_snapshot: bool = False) -> int:
        """Save changed line snapshots in one transaction."""
        if not lines:
            return 0
        saved = 0
        with SessionLocal() as session:
            triples = sorted({
                (
                    str(row.get("player", "")).strip(),
                    str(row.get("stat", "")).strip(),
                    str(row.get("platform", "")).strip(),
                )
                for row in lines
                if row.get("player") and row.get("stat") and row.get("platform")
            })
            recent_rows = []
            # Query exact markets in bounded chunks. Independent IN clauses
            # create a player x stat x platform cross-product on large boards.
            for offset in range(0, len(triples), 250):
                recent_rows.extend(
                    session.query(PropLineHistoryModel)
                    .filter(
                        tuple_(
                            PropLineHistoryModel.player,
                            PropLineHistoryModel.stat,
                            PropLineHistoryModel.platform,
                        ).in_(triples[offset:offset + 250])
                    )
                    .order_by(PropLineHistoryModel.recorded_at.desc(), PropLineHistoryModel.id.desc())
                    .all()
                )
            recent_rows.sort(key=lambda row: (row.recorded_at, row.id), reverse=True)
            latest: dict[tuple[str, str, str, str, str], PropLineHistoryModel] = {}
            for item in recent_rows:
                key = (
                    canonical_person_key(item.player),
                    _stat_key(item.stat),
                    item.platform,
                    canonical_matchup_key(getattr(item, "game", "")),
                    str(getattr(item, "line_offer_type", "standard") or "standard").lower(),
                )
                latest.setdefault(key, item)
            for row in lines:
                player = str(row.get("player", "")).strip()
                stat = str(row.get("stat", "")).strip()
                platform = str(row.get("platform", "")).strip()
                line = row.get("line")
                game = str(row.get("game", "")).strip()
                game_time = str(row.get("game_time", "")).strip()
                offer_type = str(row.get("line_offer_type") or row.get("odds_type") or "standard").strip().lower()
                if not player or not stat or not platform or line is None:
                    continue
                player_key = canonical_person_key(player)
                game_key = canonical_matchup_key(game)
                key = (player_key, _stat_key(stat), platform, game_key, offer_type)
                last = latest.get(key)
                line_value = float(line)
                if force_snapshot or last is None or last.line != line_value:
                    snapshot = PropLineHistoryModel(
                        player=player, stat=stat, platform=platform, line=line_value,
                        game=game, game_time=game_time, line_offer_type=offer_type,
                    )
                    session.add(snapshot)
                    latest[key] = snapshot
                    saved += 1
            if saved:
                session.commit()
        return saved

    @staticmethod
    def get_history(
        player: str,
        stat: str,
        platform: str,
        game: str | None = None,
        line_offer_type: str | None = None,
        *,
        allow_identity_fallback: bool = True,
    ) -> list[dict]:
        """Return recorded snapshots oldest-first as list of {line, recorded_at}."""
        with SessionLocal() as session:
            base_query = session.query(PropLineHistoryModel).filter(
                PropLineHistoryModel.platform == platform,
                PropLineHistoryModel.stat.in_(stat_alias_labels(stat)),
            )
            candidates = (
                base_query
                .filter_by(player=player)
                .order_by(PropLineHistoryModel.recorded_at.asc())
                .all()
            )
            player_key = canonical_person_key(player)
            if not candidates:
                candidates = (
                    base_query
                    .filter(func.lower(PropLineHistoryModel.player) == str(player).strip().lower())
                    .order_by(PropLineHistoryModel.recorded_at.asc())
                    .all()
                )
            if candidates:
                rows = candidates
            elif allow_identity_fallback:
                candidates = base_query.order_by(PropLineHistoryModel.recorded_at.asc()).all()
                rows = [
                    row for row in candidates
                    if canonical_person_key(row.player) == player_key and _stat_key(row.stat) == _stat_key(stat)
                ]
            else:
                rows = []
            if game:
                game_key = canonical_matchup_key(game)
                rows = [row for row in rows if canonical_matchup_key(getattr(row, "game", "")) == game_key]
            if line_offer_type:
                offer_key = str(line_offer_type).strip().lower()
                rows = [
                    row for row in rows
                    if str(getattr(row, "line_offer_type", "standard") or "standard").lower() == offer_key
                ]
            return [
                {
                    "line": r.line,
                    "recorded_at": r.recorded_at,
                    "game": getattr(r, "game", "") or "",
                    "game_time": getattr(r, "game_time", "") or "",
                    "line_offer_type": getattr(r, "line_offer_type", "standard") or "standard",
                }
                for r in rows
            ]

    @staticmethod
    def latest_previous(player: str, stat: str, platform: str) -> float | None:
        """Return the second-most-recent line value, or None if fewer than 2 records."""
        with SessionLocal() as session:
            candidates = (
                session.query(PropLineHistoryModel)
                .filter_by(stat=stat, platform=platform)
                .order_by(PropLineHistoryModel.recorded_at.desc())
                .limit(200)
                .all()
            )
            player_key = canonical_person_key(player)
            rows = [row for row in candidates if canonical_person_key(row.player) == player_key][:2]
            return rows[1].line if len(rows) >= 2 else None
