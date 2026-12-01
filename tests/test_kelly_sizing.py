from decimal import Decimal as D

import pytest

from analytics.kelly import size_kelly


def sizing(outcomes, **kwargs):
    return size_kelly(
        outcomes,
        **({"available_bankroll": D("500"), "maximum_entry_risk": D(".02"),
            "inputs_verified": True} | kwargs),
    )


def test_quarter_kelly_caps_stake_and_remaining_exposure():
    outcomes = [(D(".4"), D("3")), (D(".6"), D("0"))]
    result = sizing(outcomes)
    assert (result.full_fraction, result.fractional_fraction, result.stake) == (D(".10"), D(".025"), D("10"))
    assert result.remaining_bankroll == D("490")
    assert sizing(outcomes, exposure_limits=(D("3.04"),), increment=D(".10")).stake == D("3")
    assert sizing(outcomes, exposure_limits=(D("3"),), minimum_stake=D("5")).reason == "below_minimum"
    assert sizing(outcomes, inputs_verified=False).reason == "unverified_inputs"
    assert sizing(outcomes, available_bankroll=D("0")).stake == 0


@pytest.mark.parametrize(("probability", "gross", "roi"), [(".30", "3", "-.10"), (".50", "2", "0")])
def test_nonpositive_edge_is_zero(probability, gross, roi):
    p = D(probability)
    result = sizing([(p, D(gross)), (1 - p, D("0"))])
    assert result.expected_roi == D(roi)
    assert result.stake == 0 and result.reason == "no_positive_edge"


def test_generalized_kelly_handles_partial_return_and_refund():
    result = sizing([(D(".20"), D("4")), (D(".30"), D("1.5")),
                     (D(".10"), D("1")), (D(".40"), D("0"))])
    assert result.break_even_probability is None
    assert D(".20") < result.full_fraction < D(".30")
    assert result.expected_roi == D(".35")
    assert result.stake == 10


@pytest.mark.parametrize("outcomes", [[(D(".9"), D("2"))], [(D("1"), D("NaN"))], [(D("1"), D("-1"))]])
def test_invalid_distribution_is_not_sized(outcomes):
    assert sizing(outcomes).reason == "invalid_inputs"
