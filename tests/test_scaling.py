"""Tests for the real-testbed what-if (scaling experiment) helpers."""

import pytest

from storefront.scaling import compare_to_baseline, validate_params

SWEEP = {"levels": [50.0, 100.0], "step_seconds": 5.0, "checkout_share": 0.5}


def _pt(ok, bad, top=400.0, low=50.0):
    return {"last_rps_meeting_slo": ok, "first_rps_violating_slo": bad, "tested_rps": [low, top]}


def test_validate_params_accepts_real_knob_and_dedupes():
    p = validate_params({"factor": "checkout_workers", "values": [1, 2, 2, 4]}, SWEEP)
    assert p["values"] == [1, 2, 4]
    assert p["base"]["checkout_workers"] == 1
    assert p["sweep"] == SWEEP


@pytest.mark.parametrize(
    "params",
    [
        {"factor": "cpu_cores", "values": [1, 2]},  # not a knob the local testbed has
        {"factor": "checkout_workers", "values": [1]},  # needs at least two values
        {"factor": "checkout_workers", "values": [1, 9]},  # out of range
        {"factor": "checkout_workers", "values": [1, 2, 3, 4, 5, 6, 7]},  # too many
    ],
)
def test_validate_params_rejects(params):
    with pytest.raises(ValueError):
        validate_params(params, SWEEP)


def test_compare_shifted_and_unchanged():
    assert compare_to_baseline(_pt(200, 250), _pt(300, 350)).startswith("shifted +50%")
    assert compare_to_baseline(_pt(200, 250), _pt(200, 250)).startswith("unchanged")


def test_compare_not_observed_keeps_region():
    msg = compare_to_baseline(_pt(200, 250), _pt(400, None, top=400))
    assert "not observed within tested region" in msg and "400" in msg


def test_compare_violated_everywhere():
    assert compare_to_baseline(_pt(200, 250), _pt(None, 50)).startswith("violated at every")
