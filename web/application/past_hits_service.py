"""Build a paper research card from past hits rechecked at the current line."""

from datetime import date
from math import isfinite, sqrt

from analytics.card_outcome_audit import VERIFIED_SOURCES
from utils.entity_normalization import canonical_matchup_key, canonical_person_key
from utils.stat_normalization import canonical_stat_label


def past_hits_card(hits, offers, history_for, *, sport: str, legs: int, day: date) -> dict:
    def key(row):
        return (canonical_person_key(row.get("player")), canonical_stat_label(row.get("stat")),
                str(row.get("direction") or "Over").title())

    winners = {key(row): row for row in hits if str(row.get("final_source") or "").lower() in VERIFIED_SOURCES}
    candidates = []
    histories = {}
    seen_offers: set[tuple[str, str, str, str, float]] = set()
    for offer in offers:
        if len(seen_offers) >= 48:
            break
        player, stat, direction = key(offer)
        winner = winners.get((player, stat, direction))
        game = canonical_matchup_key(offer.get("game"))
        try:
            line = float(offer["line"])
        except (KeyError, TypeError, ValueError):
            continue
        market = (player, stat, direction, game, line)
        if (not player or not winner or market in seen_offers or not isfinite(line) or "@" not in game
                or direction not in {"Over", "Under"}):
            continue
        seen_offers.add(market)
        if (player, stat) not in histories:
            histories[(player, stat)] = history_for(offer["player"], stat, sport)
        values: dict[tuple[date, str], float] = {}
        for row in histories[(player, stat)]:
            try:
                game_day = date.fromisoformat(str(row.get("game_date") or "")[:10])
                actual = float(row["actual"])
            except (KeyError, ValueError, TypeError):
                continue
            matchup = canonical_matchup_key(row.get("game"))
            if (game_day < day and matchup and isfinite(actual)
                    and str(row.get("source") or "").lower() in VERIFIED_SOURCES
                    and str(row.get("status") or "").lower() == "played"):
                values.setdefault((game_day, matchup), actual)
        finals = [actual for _, actual in sorted(values.items(), reverse=True)[:15]]
        decisions = [actual for actual in finals if actual != line]
        if len(decisions) < 5:
            continue
        wins = sum((actual > line) == (direction == "Over") for actual in decisions)
        n = len(decisions)
        rate = wins / n
        z = 1.96
        floor = (rate + z*z/(2*n) - z*sqrt((rate*(1-rate) + z*z/(4*n))/n)) / (1 + z*z/n)
        if rate <= 0.5:
            continue
        candidates.append((floor, player, game, {
            **offer, "stat": stat, "line": line, "direction": direction,
            "past_hits_evidence": {"wins": wins, "decisions": n, "pushes": len(finals) - n,
                                   "previous_line": winner.get("line"), "previous_final": winner.get("actual"),
                                   "previous_game": winner.get("game")},
        }))
    selected, players = [], set()
    games: dict[str, int] = {}
    for _, player, game, prop in sorted(candidates, key=lambda row: (-row[0], row[1], row[2])):
        if player in players or games.get(game, 0) >= 2:
            continue
        selected.append(prop)
        players.add(player)
        games[game] = games.get(game, 0) + 1
        if len(selected) == legs:
            break
    return {"props": selected if len(selected) == legs else [], "available_legs": len(selected), "entry_mode": "paper"}
