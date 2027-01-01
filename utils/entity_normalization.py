from __future__ import annotations

import re
import unicodedata

_LEAGUE_TEAM_ALIASES = {
    "NCAAM": {"CLMB": "COLU", "COOK": "BCU", "BUT": "BTLR"},
    "NCAAF": {"TARL": "TAR", "SCAR": "SC"},
    "NFL": {"LA": "LAR", "JAC": "JAX"},
}


def canonical_person_key(value: object) -> str:
    """Return an accent-insensitive key for matching the same person across providers."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    ascii_text = "".join(character for character in text if not unicodedata.combining(character))
    return "".join(character for character in ascii_text.casefold() if character.isalnum())


def same_person(left: object, right: object) -> bool:
    left_key = canonical_person_key(left)
    return bool(left_key) and left_key == canonical_person_key(right)


def canonical_matchup_key(
    value: object, aliases: dict[str, str] | None = None, *, sport: object = ""
) -> str:
    """Normalize a two-team matchup without treating home/away order as identity."""
    text = unicodedata.normalize("NFKD", str(value or "")).upper().strip()
    if not text:
        return ""
    normalized = re.sub(r"\s+(?:VS\.?|V\.?|VERSUS|AT)\s+", "@", text)
    normalized = re.sub(r"\s+(?:-|·)\s+", "@", normalized)
    parts = [part.strip() for part in re.split(r"[@/]", normalized) if part.strip()]
    keys = [canonical_team_key(part, aliases, sport=sport) for part in parts]
    keys = [key for key in keys if key]
    if len(keys) == 2:
        return "@".join(sorted(keys))
    return canonical_team_key(normalized, aliases, sport=sport)


def canonical_team_key(
    value: object, aliases: dict[str, str] | None = None, *, sport: object = ""
) -> str:
    key = canonical_person_key(value).upper()
    league_aliases = _LEAGUE_TEAM_ALIASES.get(str(sport or "").strip().upper(), {})
    return league_aliases.get(key, (aliases or {}).get(key, key))
