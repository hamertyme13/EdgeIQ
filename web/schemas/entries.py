from math import isfinite
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from utils.platforms import canonical_platform, maximum_entry_legs


class PropPayload(BaseModel):
    player: str
    player_identity_id: int | None = None
    player_provider: str = ""
    provider_player_id: str = ""
    provider_event_id: str = ""
    provider_offer_id: str = ""
    offer_snapshot_id: str = ""
    team: str = ""
    position: str = ""
    sport: str
    stat: str
    line: float
    baseline_line: float | None = None
    standard_line: float | None = None
    line_offer_type: str = "standard"
    adjusted_line: bool = False
    is_discounted_line: bool = False
    is_premium_line: bool = False
    line_discount: float = 0.0
    projection: float | None = None
    confidence: float | None = Field(default=None, ge=0, le=100)
    projection_source: str = ""
    auto_projected: bool = False
    direction: Literal["Over", "Under"] | None = None
    platform: str = "PrizePicks"
    game: str = ""
    game_time: str = ""
    season_type: str = ""
    trending_count: int = 0
    model_version: str = ""
    feature_as_of: str = ""
    forecast_snapshot: dict = Field(default_factory=dict)
    forecast_paid_eligible: bool = False
    recommendation_snapshot_id: str = ""
    leg_recommendation_snapshot_id: str = ""


class EntryPayload(BaseModel):
    platform: str = "PrizePicks"
    wager: float = Field(default=0.0, ge=0)
    provider_available_balance: float | None = Field(default=None, ge=0)
    multiplier: float = Field(default=1.0, ge=1)
    payout_type: Literal["standard", "flex"] = "standard"
    payout_schedule: dict[str, float] = Field(default_factory=dict)
    payout_promotion: Literal["unknown", "none", "applied"] = "unknown"
    recommended_by_app: bool = False
    recommendation_snapshot_id: str = ""
    tracking_override: bool = False
    entry_mode: Literal["real", "paper"] = "real"
    props: list[PropPayload]

    @model_validator(mode="after")
    def detect_source_platform(self):
        explicit_sources = {
            canonical_platform(prop.platform)
            for prop in self.props
            if "platform" in prop.model_fields_set and str(prop.platform or "").strip()
        }
        if len(explicit_sources) > 1:
            sources = ", ".join(sorted(explicit_sources))
            raise ValueError(
                f"This entry contains props from multiple sportsbooks ({sources}). "
                "Build one entry per sportsbook."
            )
        detected = next(iter(explicit_sources), canonical_platform(self.platform, "PrizePicks"))
        max_legs = maximum_entry_legs(detected)
        if len(self.props) > max_legs:
            raise ValueError(
                f"{detected} entries support at most {max_legs} legs."
            )
        self.platform = detected
        if (self.payout_schedule and detected == "PrizePicks" and self.payout_type == "standard"
                and len(self.props) == 2 and (not self.payout_schedule.keys() <= {"0", "1", "2"}
                    or any(not isfinite(value) or value < 0 for value in self.payout_schedule.values())
                    or self.payout_schedule.get("2", 0) <= 1
                    or any(self.payout_schedule.get(wins, 0) != 0 for wins in ("0", "1")))):
            raise ValueError(
                "Enter the two-correct payout shown for this PrizePicks Power Play (example: 2:3). "
                "Do not enter tie, void, or reduced-card payouts in this field."
            )
        if self.payout_schedule:
            leg_count = len(self.props)
            if (leg_count < 2 or not self.payout_schedule.keys() <= {str(wins) for wins in range(leg_count + 1)}
                    or any(not isfinite(value) or value < 0 for value in self.payout_schedule.values())
                    or self.payout_schedule.get(str(leg_count), 0) <= 1):
                raise ValueError("Payout tiers must match this card and include an all-correct multiplier above 1.")
            if self.payout_type == "standard" and any(
                wins != str(leg_count) and value != 0 for wins, value in self.payout_schedule.items()
            ):
                raise ValueError("Power payouts only accept a positive multiplier for all picks correct.")
            if detected == "PrizePicks" and self.payout_type == "flex" and not all(
                str(wins) in self.payout_schedule for wins in range(1, leg_count + 1)
            ):
                raise ValueError("Enter the full Flex payout table, including zero for tiers that pay nothing.")
        for prop in self.props:
            if "platform" not in prop.model_fields_set or not str(prop.platform or "").strip():
                prop.platform = detected
            offer_type = str(prop.line_offer_type or "standard").strip().lower()
            if (
                detected == "PrizePicks"
                and (offer_type == "demon" or prop.is_premium_line)
                and prop.direction == "Under"
            ):
                raise ValueError(
                    f"{prop.player} uses a PrizePicks Demon line, which only supports Over. "
                    "Change this leg to Over or choose the standard line."
                )
        return self


class ShareSlipPayload(EntryPayload):
    note: str = ""


class AutoPaperCalibrationPayload(BaseModel):
    pregame_only: bool = False
    platform: str = "PrizePicks"
    sport: str = "All Sports"
    leg_count: int = Field(default=2, ge=2, le=6)
    max_entries: int = Field(default=3, ge=1, le=10)
    standard_batch: bool = False
    include_prizepicks_alternates: bool = False
    high_only: bool = False
    batch_plan: list[int] | None = Field(default=None, min_length=1, max_length=6)
    prefer_confirmed: bool = True
    dry_run: bool = False

    @field_validator("batch_plan")
    @classmethod
    def validate_batch_plan(cls, value: list[int] | None) -> list[int] | None:
        if value is not None and any(legs < 2 or legs > 6 for legs in value):
            raise ValueError("Paper calibration cards must contain between 2 and 6 legs.")
        return value


class AiEntryReviewPayload(EntryPayload):
    question: str = "Should I place this entry?"


class RevisedPayoutPayload(BaseModel):
    return_cents: int = Field(strict=True, ge=0, le=100_000_000)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirm: Literal[True]


class SettlePayload(BaseModel):
    result: Literal["Win", "Loss", "Push", "DNP"]
    dnp_legs: int = Field(default=0, ge=0)


class BetPayload(BaseModel):
    sport: str
    game: str
    description: str
    odds: int
    wager: float = Field(gt=0)
    result: Literal["Win", "Loss", "Push"]
    platform: str = ""
    stat_type: str = ""
    win_probability: float = 0
