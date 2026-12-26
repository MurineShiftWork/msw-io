"""The settings envelope: core keys typed and closed, and where each key may be set."""

from __future__ import annotations

import pytest
from config_v3_support import (
    S1,
    TREE,
    installed_rce_claim,  # noqa: F401 - autouse fixture
    request,
)

from murineshiftwork.config import (
    ConfigError,
    ConfigValidationError,
    RunSource,
    load_config,
    resolve,
)
from murineshiftwork.config.loader import merge_fragments
from murineshiftwork.config.merge import INHERIT
from murineshiftwork.config.settings import (
    allowed_levels,
    check_envelope,
    level_problems,
)


@pytest.fixture
def config():
    return load_config(TREE, source=RunSource(revision="rev-1"))


def _setup(settings):
    return {
        "schema_version": 3,
        "machines": {"m": {}},
        "setups": {"s": {"machine": "m", "settings": settings}},
    }


def _subject(settings):
    return {
        "schema_version": 3,
        "subjects": {"_t": {"settings": settings}},
    }


@pytest.mark.parametrize(
    ("settings", "match"),
    [
        ({"barcod": {"bits": 20}}, r"settings\.barcod: Extra inputs"),
        ({"barcode": {"bit_duration_ms": 100}}, r"settings\.barcode\.bit_duration_ms"),
        ({"barcode": {"bits": "many"}}, r"settings\.barcode\.bits"),
        ({"cameras": {"failure": "ignore"}}, r"settings\.cameras\.failure"),
        (
            {"sound": {"reward": {"amplitude": 2}}},
            r"settings\.sound\.reward\.amplitude",
        ),
        ({"task": {"x": 1}}, r"settings\.tasks\.<task name>"),
    ],
)
def test_envelope_refuses_unknown_and_mistyped_keys(settings, match):
    with pytest.raises(ValueError, match=match):
        check_envelope(settings)
    with pytest.raises(ConfigValidationError, match=match):
        merge_fragments([("f", _setup(settings))])


def test_envelope_takes_partial_blocks_nulls_and_inherit_markers():
    check_envelope(
        {
            "barcode": {"bits": 20, "bit_duration_s": None},
            "sound": {"reward": {"kind": "tone", "frequency_hz": INHERIT}},
            "hooks": {"labwatch": {"phase": "post_task", "url_key": "lw"}},
            "tasks": {"anything": {"free": [1, 2]}},
            "absent": INHERIT,
        }
    )


def test_a_hook_runs_in_one_phase_or_a_list_of_them():
    check_envelope({"hooks": {"lw": {"phase": ["pre_task", "post_task"]}}})
    check_envelope({"hooks": {"lw": {"phase": ["post_task"]}}})
    for bad in ([], ["post_task", "post_task"], ["during"], "during"):
        with pytest.raises(ValueError, match=r"hooks\.lw\.phase|phase"):
            check_envelope({"hooks": {"lw": {"phase": bad}}})


@pytest.mark.parametrize("value", ["false", "no", 0, 1, "true"])
def test_a_hook_is_switched_by_a_boolean_only(value):
    with pytest.raises(ValueError, match=r"hooks\.lw\.enabled"):
        check_envelope({"hooks": {"lw": {"enabled": value}}})
    check_envelope({"hooks": {"lw": {"enabled": False}}})


def test_allowed_levels_take_the_longest_listed_path():
    assert "subject" in allowed_levels(("cameras", "record", "cameras"))
    assert "subject" not in allowed_levels(("cameras", "failure"))
    assert allowed_levels(("barcode", "bits")) == allowed_levels(("barcode",))


@pytest.mark.parametrize(
    ("settings", "level", "bad"),
    [
        ({"barcode": {"bits": 20}}, "subject", ["barcode.bits"]),
        ({"calibration_policy": {"stale_days": 9}}, "subject", ["calibration_policy"]),
        ({"cameras": {"failure": "raise"}}, "subject", ["cameras.failure"]),
        ({"cameras": {"record": {"video": True}}}, "subject", []),
        ({"hooks": {"lw": {"enabled": False}}}, "subject", []),
        ({"hooks": {"lw": {"phase": "pre_task"}}}, "run", ["hooks.lw.phase"]),
        ({"hooks": {"lw": {"phase": "pre_task"}}}, "setup", []),
        ({"tasks": {"t": {"x": 1}}}, "machine", ["tasks.t.x"]),
    ],
)
def test_level_problems(settings, level, bad):
    problems = level_problems(settings, level)
    assert len(problems) == len(bad)
    for problem, key in zip(problems, bad, strict=True):
        assert f"settings.{key}" in problem and repr(level) in problem


def test_a_key_at_a_level_it_is_not_allowed_at_fails_the_load():
    with pytest.raises(ConfigValidationError, match=r"subjects\._t: settings\.barcode"):
        merge_fragments([("f", _subject({"barcode": {"bits": 20}}))])


def test_run_values_are_checked_at_resolve(config):
    with pytest.raises(ConfigError, match="calibration_policy.stale_days"):
        resolve(
            config,
            request(
                "setup-a",
                S1,
                "task_a",
                overrides={"calibration_policy": {"stale_days": 9}},
            ),
        )
    with pytest.raises(ConfigError, match=r"'subject'"):
        resolve(
            config, request("setup-a", S1, "task_a", sets=["subject:barcode.bits=8"])
        )
    # a level that may set the key
    run = resolve(
        config, request("setup-a", S1, "task_a", sets=["setup:barcode.bits=8"])
    ).run
    assert run.settings["barcode"]["bits"] == 8
