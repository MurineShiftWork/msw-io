"""Units: conversions for the migration and the suffix rule."""

from __future__ import annotations

import math

import pytest
from pydantic import BaseModel

from murineshiftwork.components import (
    Fraction,
    Seconds,
    declared_unit,
    migrate_duration,
    ms_to_s,
    percent_to_fraction,
    seconds_key,
    to_seconds,
    unit_mismatches,
)


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [
        (35, "ms", 0.035),
        (1.1, "ms", 0.0011),
        (0.5, "s", 0.5),
        (2.5, "min", 150.0),
        (1, "h", 3600.0),
        (0, "ms", 0.0),
    ],
)
def test_to_seconds_is_exact_for_the_written_value(value, unit, expected):
    assert to_seconds(value, unit) == expected


@pytest.mark.parametrize("bad", [-1, math.nan, math.inf])
def test_to_seconds_refuses_sentinels_and_non_finite(bad):
    with pytest.raises(ValueError):
        ms_to_s(bad)


@pytest.mark.parametrize("bad", [True, "35", None])
def test_to_seconds_refuses_non_numbers(bad):
    with pytest.raises(TypeError):
        ms_to_s(bad)


@pytest.mark.parametrize(
    ("value", "expected"), [(10, 0.1), (50, 0.5), (0, 0.0), (100, 1.0), (12.5, 0.125)]
)
def test_percent_to_fraction(value, expected):
    assert percent_to_fraction(value) == expected


@pytest.mark.parametrize("bad", [-1, 100.5])
def test_percent_to_fraction_refuses_out_of_range(bad):
    with pytest.raises(ValueError):
        percent_to_fraction(bad)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("bit_duration_ms", "bit_duration_s"),
        ("stop_time_min", "stop_time_s"),
        ("iti_s", "iti_s"),
        ("_ms", "_ms"),
        ("reward_amount_ul", "reward_amount_ul"),
    ],
)
def test_seconds_key(key, expected):
    assert seconds_key(key) == expected


def test_migrate_duration_renames_and_converts():
    assert migrate_duration("bit_duration_ms", 100) == ("bit_duration_s", 0.1)
    assert migrate_duration("stop_time_min", 90) == ("stop_time_s", 5400.0)
    assert migrate_duration("iti_s", 0.4) == ("iti_s", 0.4)


class _Units(BaseModel):
    delay_s: Seconds
    maybe_s: Seconds | None = None
    probability: Fraction
    many_s: list[Seconds] = []


class _Bad(BaseModel):
    delay_s: float
    window_ms: float
    chance_pct: float


def test_declared_unit_reads_through_optional_and_list():
    assert declared_unit(_Units, "delay_s") == "s"
    assert declared_unit(_Units, "maybe_s") == "s"
    assert declared_unit(_Units, "many_s") == "s"
    assert declared_unit(_Units, "probability") == "1"
    assert declared_unit(_Bad, "delay_s") is None


def test_unit_mismatches():
    assert unit_mismatches(_Units) == []
    problems = unit_mismatches(_Bad)
    assert len(problems) == 3
    assert any("delay_s" in p for p in problems)
    assert any("window_ms" in p and "retired" in p for p in problems)


def test_unit_shows_in_json_schema():
    props = _Units.model_json_schema()["properties"]
    assert props["delay_s"]["x-unit"] == "s"
    assert props["probability"]["x-unit"] == "1"
    assert props["probability"]["maximum"] == 1
