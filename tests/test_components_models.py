"""Reward, valve calibration, statuses, trial time and clocks: round trips and refusals."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import BaseModel, ValidationError

import murineshiftwork.components as components
from murineshiftwork.components import (
    ENDED_OK,
    KEEP_UNKNOWN,
    STATUSES,
    CalibrationPoint,
    CalibrationProvenance,
    ClockMap,
    Clocks,
    Component,
    Reward,
    RewardLine,
    RewardSpec,
    TrialTime,
    ValveCalibration,
    ValveFit,
    check_status,
    is_status,
    unit_mismatches,
)
from murineshiftwork.components.calibration import points_sha256
from murineshiftwork.namespace.manifest import (
    ACQUISITION_STATUSES,
    ACQUISITION_STATUSES_ENDED_OK,
)

T0 = datetime(2026, 11, 20, 14, 30, tzinfo=timezone(timedelta(hours=1)))

SAMPLES: dict[type[BaseModel], dict] = {
    RewardSpec: {"amount": 2.5, "unit": "ul"},
    RewardLine: {"modality": "liquid", "substance": "milkshake"},
    Reward: {
        "modality": "solid",
        "substance": "pellet",
        "amount": 2,
        "unit": "count",
        "basis": "commanded",
        "port": 3,
    },
    CalibrationPoint: {"open_s": 0.02, "volume_ul": 1.4},
    ValveFit: {
        "model": "linear",
        "coefficients": {"a": 60.0, "b": 0.1},
        "r2": 0.99,
        "points_sha256": "0" * 64,
    },
    CalibrationProvenance: {"source": "procedure", "run_id": "r1", "operator": "op"},
    ValveCalibration: {
        "substance": "water",
        "measured_at": "2026-11-20T14:30:00+01:00",
        "points": [
            {"open_s": 0.01, "volume_ul": 0.6},
            {"open_s": 0.03, "volume_ul": 2},
        ],
        "fit": {"model": "exponential"},
        "provenance": {"source": "migrated", "note": "from the v2 setup file"},
    },
    TrialTime: {
        "end_wall": "2026-11-20T14:31:02.250000+01:00",
        "start_bpod": 12.5,
        "end_bpod": 20.75,
    },
    ClockMap: {"origin_wall": "2026-11-20T14:30:00Z", "rate": 1.0, "method": "start"},
    Clocks: {"bpod": {"origin_wall": "2026-11-20T14:30:00Z"}},
}

COMPONENT_MODELS = [
    obj
    for name in components.__all__
    if isinstance(obj := getattr(components, name), type)
    and issubclass(obj, BaseModel)
    and obj not in (Component, components.VersionedModel)
]


def test_every_exported_model_has_a_sample():
    assert set(COMPONENT_MODELS) == set(SAMPLES)


@pytest.mark.parametrize("cls", list(SAMPLES), ids=lambda c: c.__name__)
def test_round_trip_through_json(cls):
    model = cls.model_validate(SAMPLES[cls])
    text = model.model_dump_json()
    again = cls.model_validate_json(text)
    assert again == model
    assert again.model_dump_json() == text
    # plain json can read it back, so it holds no NaN and no custom encodings
    assert json.loads(text) == model.model_dump(mode="json")


@pytest.mark.parametrize("cls", list(SAMPLES), ids=lambda c: c.__name__)
def test_schema_has_no_tuples(cls):
    assert "prefixItems" not in json.dumps(cls.model_json_schema())


@pytest.mark.parametrize("cls", list(SAMPLES), ids=lambda c: c.__name__)
def test_unit_suffixes_match(cls):
    assert unit_mismatches(cls) == []


@pytest.mark.parametrize(
    "cls", [c for c in SAMPLES if c is not Clocks], ids=lambda c: c.__name__
)
def test_unknown_keys_refused_unless_kept(cls):
    data = {**SAMPLES[cls], "typo_key": 1}
    with pytest.raises(ValidationError, match="unknown keys"):
        cls.model_validate(data)
    kept = cls.model_validate(data, context={KEEP_UNKNOWN: True})
    assert kept.model_dump()["typo_key"] == 1
    assert cls.model_json_schema()["additionalProperties"] is False


@pytest.mark.parametrize("cls", list(SAMPLES), ids=lambda c: c.__name__)
def test_frozen(cls):
    model = cls.model_validate(SAMPLES[cls])
    field = next(iter(cls.model_fields))
    with pytest.raises(ValidationError):
        setattr(model, field, None)


def test_unknown_keys_nested_are_refused():
    data = json.loads(json.dumps(SAMPLES[ValveCalibration]))
    data["points"][0]["temperature"] = 21
    with pytest.raises(ValidationError, match="unknown keys"):
        ValveCalibration.model_validate(data)
    kept = ValveCalibration.model_validate(data, context={KEEP_UNKNOWN: True})
    assert kept.model_dump()["points"][0]["temperature"] == 21


# --- reward ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"amount": float("nan"), "unit": "ul"},
        {"amount": float("inf"), "unit": "ul"},
        {"amount": -1, "unit": "ul"},
        {"amount": 1, "unit": "ml"},
        {"amount": 1.5, "unit": "count"},
        {"amount": 1},
    ],
)
def test_reward_spec_refusals(bad):
    with pytest.raises(ValidationError):
        RewardSpec.model_validate(bad)


def test_reward_refuses_nan_in_json():
    with pytest.raises(ValidationError):
        RewardSpec.model_validate_json('{"amount": NaN, "unit": "ul"}')


@pytest.mark.parametrize(
    "change",
    [
        {"modality": "gas"},
        {"modality": "solid", "unit": "ul"},
        {"substance": "  "},
        {"basis": "estimated"},
        {"port": -1},
    ],
)
def test_reward_refusals(change):
    base = {"modality": "liquid", "substance": "water", "amount": 2, "unit": "ul"}
    with pytest.raises(ValidationError):
        Reward.model_validate({**base, **change})


def test_reward_defaults_and_parts():
    line = RewardLine(modality="liquid", substance="Water ")
    spec = RewardSpec(amount=3, unit="ul")
    reward = Reward.from_parts(line, spec, port=2)
    assert reward.substance == "water"
    assert reward.basis == "commanded"
    assert reward.port == 2
    assert isinstance(reward, RewardSpec)
    assert reward.model_dump(mode="json") == {
        "modality": "liquid",
        "substance": "water",
        "amount": 3.0,
        "unit": "ul",
        "basis": "commanded",
        "port": 2,
    }


# --- valve calibration ------------------------------------------------------------


def _provenance():
    return CalibrationProvenance(source="migrated")


def test_calibration_from_pairs_and_back():
    cal = ValveCalibration.from_pairs(
        [[0.01, 0.6], [0.02, 1.4]],
        substance="water",
        measured_at=T0,
        provenance=_provenance(),
    )
    assert cal.points[1] == CalibrationPoint(open_s=0.02, volume_ul=1.4)
    assert cal.pairs() == [[0.01, 0.6], [0.02, 1.4]]
    assert cal.fit.model == "exponential"


@pytest.mark.parametrize("bad", [[[0.01]], [[0.01, 0.6, 3]]])
def test_calibration_from_pairs_refuses_bad_pairs(bad):
    with pytest.raises(ValueError):
        ValveCalibration.from_pairs(
            bad, substance="water", measured_at=T0, provenance=_provenance()
        )


@pytest.mark.parametrize(
    "change",
    [
        {"measured_at": "2026-11-20T14:30:00"},
        {"measured_at": "2026-11-20"},
        {"points": []},
        {"points": [[0.01, 0.6]]},
        {"points": [{"open_s": -0.01, "volume_ul": 0.6}]},
        {"points": [{"open_s": "NaN", "volume_ul": 0.6}]},
        {"fit": {"model": "cubic"}},
        {"fit": {"model": "linear", "coefficients": {"a": 1, "b": 2, "c": 3}}},
        {"fit": {"model": "linear", "coefficients": {"a": 1, "b": 2}}},
        {"fit": {"model": "linear", "points_sha256": "0" * 64}},
        {
            "fit": {
                "model": "linear",
                "coefficients": {"a": 1, "b": 2},
                "points_sha256": "0" * 64,
            }
        },
        {"fit": {"model": "linear", "r2": 1.5}},
        {"provenance": {"source": "guessed"}},
    ],
)
def test_calibration_refusals(change):
    with pytest.raises(ValidationError):
        ValveCalibration.model_validate({**SAMPLES[ValveCalibration], **change})


def test_a_stored_fit_names_its_points():
    cal = ValveCalibration.model_validate(SAMPLES[ValveCalibration])
    fit = {
        "model": "linear",
        "coefficients": {"a": 80.0, "b": -0.2},
        "points_sha256": points_sha256(cal.points),
    }
    fitted = ValveCalibration.model_validate({**SAMPLES[ValveCalibration], "fit": fit})
    assert fitted.fit.points_sha256 == points_sha256(fitted.points)
    moved = [{"open_s": 0.01, "volume_ul": 0.7}, {"open_s": 0.03, "volume_ul": 2}]
    with pytest.raises(ValidationError, match="points changed after the fit"):
        ValveCalibration.model_validate(
            {**SAMPLES[ValveCalibration], "fit": fit, "points": moved}
        )
    # the spelling of a number does not change the hash
    spelled = [{"open_s": 1e-2, "volume_ul": 0.6}, {"open_s": 0.03, "volume_ul": 2.0}]
    ValveCalibration.model_validate(
        {**SAMPLES[ValveCalibration], "fit": fit, "points": spelled}
    )


# --- statuses ---------------------------------------------------------------------


def test_one_status_list():
    assert STATUSES == (
        "running",
        "complete",
        "stopped",
        "aborted",
        "interrupted",
        "partial",
        "failed",
    )
    assert ACQUISITION_STATUSES is STATUSES
    assert ACQUISITION_STATUSES_ENDED_OK is ENDED_OK
    assert set(ENDED_OK) <= set(STATUSES)


def test_check_status():
    for status in STATUSES:
        assert check_status(status) == status
        assert is_status(status)
    for bad in ("completed", "Complete", "", None, 1):
        assert not is_status(bad)
        with pytest.raises(ValueError):
            check_status(bad)


# --- time and clocks ----------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"end_wall": "2026-11-20T14:31:02"},
        {"end_bpod": 10.0},
        {"start_bpod": -1},
        {"end_bpod": "inf"},
    ],
)
def test_trial_time_refusals(change):
    with pytest.raises(ValidationError):
        TrialTime.model_validate({**SAMPLES[TrialTime], **change})


def test_clock_map_to_wall():
    clock = ClockMap(origin_wall=T0, rate=1.0)
    assert clock.to_wall(90.5) == T0 + timedelta(seconds=90.5)


def test_clock_fit_recovers_offset_and_rate():
    origin = datetime(2026, 12, 1, 9, tzinfo=UTC)
    pairs = [(t, origin + timedelta(seconds=3 + 1.0001 * t)) for t in (0, 50, 100, 400)]
    clock = ClockMap.fit(pairs)
    assert clock.method == "fit"
    assert clock.rate == pytest.approx(1.0001, abs=1e-9)
    assert abs((clock.origin_wall - origin).total_seconds() - 3) < 1e-5
    assert clock.max_residual_s is not None and clock.max_residual_s < 1e-5
    assert abs((clock.to_wall(200) - pairs[0][1]).total_seconds() - 200.02) < 1e-5


@pytest.mark.parametrize(
    "pairs",
    [
        [(0.0, T0)],
        [(1.0, T0), (1.0, T0 + timedelta(seconds=1))],
        [(0.0, T0), (1.0, datetime(2026, 11, 20, 14, 30))],
    ],
)
def test_clock_fit_refusals(pairs):
    with pytest.raises(ValueError):
        ClockMap.fit(pairs)


def test_clocks_mapping():
    clocks = Clocks({"bpod": ClockMap(origin_wall=T0)})
    assert clocks.to_wall("bpod", 1) == T0 + timedelta(seconds=1)
    with pytest.raises(KeyError):
        clocks.to_wall("camera", 1)


@pytest.mark.parametrize(
    "bad",
    [
        {"wall": {"origin_wall": "2026-11-20T14:30:00Z"}},
        {"Bpod": {"origin_wall": "2026-11-20T14:30:00Z"}},
        {"bpod": {"origin_wall": "2026-11-20T14:30:00"}},
        {"bpod": {"origin_wall": "2026-11-20T14:30:00Z", "rate": 0}},
    ],
)
def test_clocks_refusals(bad):
    with pytest.raises(ValidationError):
        Clocks.model_validate(bad)
