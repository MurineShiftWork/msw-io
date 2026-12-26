"""Resolver: procedure and check runs, per-level request overrides, provenance."""

from __future__ import annotations

import json

import pytest
from config_v3_support import (
    PACKAGE_DEFAULTS,
    PACKAGES,
    PS,
    RUN_ID,
    S1,
    S2,
    TREE,
    installed_rce_claim,  # noqa: F401 - autouse fixture
    request,
    resolution_of,
    settings_levels,
)
from pydantic import ValidationError

from murineshiftwork.config import (
    ConfigError,
    Provenance,
    RequirementError,
    ResolvedRun,
    RunRequest,
    RunSource,
    SubjectState,
    UnknownNameError,
    load_config,
    merge_fragments,
    parse_set,
    payload_leaves,
    resolve,
    state_revision,
)


@pytest.fixture
def config():
    return load_config(TREE, source=RunSource(revision="rev-1"))


# --- --set strings and the request ------------------------------------------------


@pytest.mark.parametrize(
    ("text", "parsed"),
    [
        ("barcode.bits=20", (None, ("barcode", "bits"), 20)),
        (
            "setup:barcode.bit_duration_s=0.1",
            ("setup", ("barcode", "bit_duration_s"), 0.1),
        ),
        ("tasks.t.ports=[1, 3]", (None, ("tasks", "t", "ports"), [1, 3])),
        ("subject:x='on'", ("subject", ("x",), "on")),
        ("x=", (None, ("x",), None)),
        ("x=a=b", (None, ("x",), "a=b")),
    ],
)
def test_parse_set(text, parsed):
    assert parse_set(text) == parsed


@pytest.mark.parametrize("text", ["novalue", "=1", "a..b=1", "nolevel:x=1", "x=on"])
def test_parse_set_refuses(text):
    with pytest.raises(ConfigError):
        parse_set(text)


def test_sets_fill_overrides_by_level_and_are_recorded():
    req = RunRequest.session(
        "setup-a",
        S1,
        "task_a",
        overrides={"barcode": {"bits": 10}},
        sets=[
            "barcode.bits=12",
            "setup:barcode.bits=30",
            "task:sound.reward.enabled=true",
        ],
    )
    assert req.overrides == {"barcode": {"bits": 12}}
    assert req.level_overrides == {
        "setup": {"barcode": {"bits": 30}},
        "task": {"sound": {"reward": {"enabled": True}}},
    }
    assert req.sets == (
        "barcode.bits=12",
        "setup:barcode.bits=30",
        "task:sound.reward.enabled=true",
    )


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"kind": "session", "setup": "s", "task": "t"}, "subject and a task"),
        ({"kind": "procedure", "setup": "s"}, "needs a procedure"),
        ({"kind": "check", "setup": "s", "task": "t"}, r"does not take \['task'\]"),
        (
            {"kind": "procedure", "setup": "s", "procedure": "p", "checks": ["x"]},
            "does not take",
        ),
        (
            {
                "kind": "check",
                "setup": "s",
                "level_overrides": {"subject": {"barcode": {"bits": 1}}},
            },
            "cannot set values at levels",
        ),
    ],
)
def test_request_fields_follow_the_kind(kwargs, match):
    with pytest.raises(ValidationError, match=match):
        RunRequest(run_id=RUN_ID, **kwargs)


# --- per-level overrides ---------------------------------------------------------------


def test_level_override_sits_at_its_level(config):
    run, prov = resolution_of(
        config,
        "setup-a",
        S1,
        "task_a",
        sets=["setup:sound.reward.amplitude=0.5", "setup:barcode.bits=24"],
    )
    levels = settings_levels(run, prov)
    # The subject still wins over a setup-level value; the defaults do not.
    assert levels["/sound/reward/amplitude"] == (0.1, "subject")
    assert levels["/barcode/bits"] == (24, "setup")
    origin = prov["/settings/barcode/bits"].origin
    assert (origin.kind, origin.level, origin.key) == (
        "request",
        "setup",
        "/level_overrides/setup/barcode/bits",
    )
    beaten = prov["/settings/sound/reward/amplitude"].overrode
    assert [(o.kind, o.level, o.value) for o in beaten] == [
        ("config", "task", 0.15),
        ("request", "setup", 0.5),
        ("package", "defaults", 0.15),
    ]


def test_run_level_beats_everything(config):
    run, prov = resolution_of(
        config, "setup-a", S1, "task_a", sets=["sound.reward.amplitude=0.7"]
    )
    assert run.settings["sound"]["reward"]["amplitude"] == 0.7
    leaf = prov["/settings/sound/reward/amplitude"]
    assert (leaf.origin.kind, leaf.level, leaf.origin.key) == (
        "request",
        "run",
        "/overrides/sound/reward/amplitude",
    )
    assert [o.level for o in leaf.overrode] == ["subject", "task", "defaults"]


# --- procedures and checks -------------------------------------------------------------


def test_procedure_resolves_with_preset_and_run_override(config):
    req = RunRequest.procedure_run(
        "setup-a",
        "flush",
        preset="wash",
        sets=["procedures.flush.cycles=50"],
        run_id=RUN_ID,
    )
    run, prov = resolve(
        config,
        req,
        package_defaults={"open_s": 0.1, "cycles": 3, "sequential": False},
        package_presets={"wash": {"sequential": True}},
        package_versions=PACKAGES,
    )
    prov.check_covers(run)
    assert run.kind == "procedure"
    assert run.subject is None and run.task is None
    assert run.procedure is not None and run.procedure.preset == "wash"
    assert run.requires == ("bpod", "box")
    assert run.settings["procedures"] == {
        "flush": {"open_s": 2.0, "cycles": 50, "pause_s": 0.5, "sequential": True}
    }
    levels = settings_levels(run, prov)
    assert levels["/procedures/flush/open_s"] == (2.0, "preset")
    assert levels["/procedures/flush/sequential"] == (True, "preset")
    assert levels["/procedures/flush/cycles"] == (50, "run")
    origin = prov["/settings/procedures/flush/open_s"].origin
    assert origin.file == "procedures/flush.yaml"
    assert origin.key == "/procedures/flush/presets/wash/open_s"
    assert [
        (o.level, o.kind, o.key)
        for o in prov["/settings/procedures/flush/open_s"].overrode
    ] == [
        ("procedure", "config", "/procedures/flush/settings/open_s"),
        ("defaults", "package", "/open_s"),
    ]
    assert (
        prov["/settings/procedures/flush/sequential"].origin.key
        == "/presets/wash/sequential"
    )
    # Task blocks never reach a procedure; shared keys do.
    assert "tasks" not in run.settings
    assert run.settings["calibration_policy"] == {"stale_days": 180}
    assert run.defaults_sha256 is not None
    assert ResolvedRun.from_json(run.to_json()) == run


def test_procedure_skips_the_valve_calibration_check(config):
    fragment = {
        "schema_version": 3,
        "machines": {"machine-a": {"boxes": {"box-a": {"valves": {"2": "<inherit>"}}}}},
    }
    doc = config.document.model_dump(mode="json", exclude_unset=True)
    loaded = merge_fragments(
        [("all", {"schema_version": 3, **doc}), ("drop", fragment)]
    )
    with pytest.raises(RequirementError, match="without a calibrated valve"):
        resolve(loaded, request("setup-a", S1, "task_a"), task_version=3)
    req = RunRequest.procedure_run("setup-a", "flush", run_id=RUN_ID)
    assert resolve(loaded, req).run.procedure is not None


@pytest.mark.parametrize(
    ("procedure", "preset", "match"),
    [("nosuch", None, "unknown procedure"), ("flush", "nosuch", "no preset")],
)
def test_procedure_unknown_names(config, procedure, preset, match):
    req = RunRequest.procedure_run("setup-a", procedure, preset=preset)
    with pytest.raises(UnknownNameError, match=match):
        resolve(config, req)


def test_procedure_known_from_its_package(config):
    req = RunRequest.procedure_run("setup-a", "calibrate", run_id=RUN_ID)
    with pytest.raises(UnknownNameError):
        resolve(config, req)
    run, _ = resolve(config, req, known_procedures=["calibrate"])
    assert run.requires == ()
    assert run.settings["procedures"] == {"calibrate": {}}


def test_check_resolves_the_setup_entities_and_shared_settings(config):
    req = RunRequest.check_run(
        "setup-c",
        ["bpod", "cameras"],
        sets=["setup:cameras.failure=abort"],
        run_id=RUN_ID,
    )
    run, prov = resolve(config, req)
    prov.check_covers(run)
    assert run.kind == "check"
    assert run.checks == ("bpod", "cameras")
    assert set(run.devices) == {"bpod-1", "stage-1", "scale-1", "speaker-1", "cams-1"}
    assert run.settings["cameras"] == {"failure": "abort"}
    assert "tasks" not in run.settings and "procedures" not in run.settings
    assert run.state == {} and run.state_revision is None
    assert prov["/settings/cameras/failure"].overrode[0].value == "continue"


def test_check_and_session_hashes_differ(config):
    session = resolution_of(config, "setup-c", S2, PS).run
    check = resolve(config, RunRequest.check_run("setup-c", run_id=RUN_ID)).run
    assert check.payload_sha256 != session.payload_sha256


# --- provenance --------------------------------------------------------------------------


def test_every_payload_leaf_has_a_provenance_record(config):
    run, prov = resolution_of(config, "setup-c", S2, PS, mode="habituation")
    leaves = set(payload_leaves(run))
    assert set(prov) == leaves
    # The payload carries the winner per leaf, outside its hash, never the chain.
    data = json.loads(run.to_json())
    assert set(data["provenance"]) == leaves
    assert not any("overrode" in rec for rec in data["provenance"].values())
    assert run.provenance == prov.winners()
    stripped = run.model_copy(update={"provenance": {}})
    assert stripped.compute_hash() == run.payload_sha256
    kinds = {leaf.origin.kind for leaf in prov.values()}
    assert kinds == {"package", "config", "request", "resolver"}
    assert prov["/run_id"].origin.origin == "request"
    assert prov["/payload_sha256"].origin.kind == "resolver"
    assert prov["/machine/name"].origin.key == "/setups/setup-c/machine"
    assert prov["/uses/bpod"].origin.file == "setups/setup-c.yaml"
    assert prov["/task/version"].origin.kind == "package"
    assert prov["/identity/project"].origin.key == f"/subjects/{S2}/identity/project"


def test_record_names_origin_key_and_line(config):
    run, prov = resolution_of(
        config,
        "setup-a",
        S1,
        "task_a",
        sets=["setup:barcode.bits=24"],
        package="task-package",
    )
    src = run.provenance["/settings/sound/reward/amplitude"]
    assert (src.level, src.origin, src.key, src.line) == (
        "subject",
        f"subjects/{S1}.yaml",
        f"/subjects/{S1}/settings/sound/reward/amplitude",
        8,
    )
    default = run.provenance["/settings/barcode/bit_duration_s"]
    assert (default.level, default.origin, default.line) == (
        "defaults",
        "pkg:task-package==1.0.0:task_a",
        None,
    )
    cli = run.provenance["/settings/barcode/bits"]
    assert (cli.level, cli.origin) == ("setup", "cli:--set")
    state = run.provenance["/state/curriculum/level"]
    assert (state.level, state.file) == ("state", f"subjects/{S1}.yaml")
    assert prov["/settings/barcode/bits"].overrode[0].origin == (
        "pkg:task-package==1.0.0:task_a"
    )


def test_payload_with_provenance_reads_back(config):
    run = resolution_of(config, "setup-a", S1, "task_a").run
    back = ResolvedRun.from_json(run.to_json())
    assert back == run
    assert back.provenance["/settings/barcode/bits"].level == "defaults"


def test_loaded_config_keeps_merge_events_and_lines(tmp_path):
    override = tmp_path / "override.yaml"
    override.write_text(
        f"schema_version: 3\nsubjects:\n  {S1}:\n    settings:\n"
        "      sound: {reward: {amplitude: <inherit>, novalue: <inherit>}}\n",
        encoding="utf-8",
    )
    loaded = load_config(TREE, [override])
    path = ("subjects", S1, "settings", "sound", "reward")
    events = [
        (e.action, e.label, e.path[-1])
        for e in loaded.events
        if e.path[: len(path)] == path and e.path[-1] in ("amplitude", "novalue")
    ]
    assert events == [
        ("set", f"subjects/{S1}.yaml", "amplitude"),
        ("cleared", "cli:-f[0]:override.yaml", "amplitude"),
        ("inherit", "cli:-f[0]:override.yaml", "novalue"),
    ]
    assert loaded.line("cli:-f[0]:override.yaml", (*path, "amplitude")) == 5
    assert loaded.line(f"subjects/{S1}.yaml", ("subjects", S1, "id")) == 5


def test_provenance_records_the_file_a_later_file_replaced(tmp_path):
    override = tmp_path / "override.yaml"
    override.write_text(
        f"schema_version: 3\nsubjects:\n  {S1}:\n    settings:\n"
        "      sound: {reward: {amplitude: 0.12}}\n",
        encoding="utf-8",
    )
    _, prov = resolution_of(load_config(TREE, [override]), "setup-a", S1, "task_a")
    leaf = prov["/settings/sound/reward/amplitude"]
    assert leaf.file == "cli:-f[0]:override.yaml"
    assert [(o.level, o.file, o.value) for o in leaf.overrode] == [
        ("subject", f"subjects/{S1}.yaml", 0.1),
        ("task", "tasks/task_a.yaml", 0.15),
        ("defaults", None, 0.15),
    ]


def test_provenance_of_a_subtree_replaced_by_a_scalar(config):
    _, prov = resolution_of(
        config,
        "setup-a",
        S1,
        "task_a",
        overrides={"tasks": {"task_a": {"reward_perturbation": "off"}}},
    )
    leaf = prov["/settings/tasks/task_a/reward_perturbation"]
    replaced = {o.key: o.value for o in leaf.overrode if o.level == "subject"}
    base = f"/subjects/{S1}/settings/tasks/task_a/reward_perturbation"
    assert replaced[f"{base}/enabled"] is True
    assert replaced[f"{base}/target"] == "position"


def test_provenance_map_round_trips_as_data(config):
    _, prov = resolution_of(config, "setup-a", S1, "task_a")
    assert prov.for_prefix("/settings/barcode").keys() == {
        "/settings/barcode/bit_duration_s",
        "/settings/barcode/bits",
    }
    assert Provenance.from_data(prov.to_data()) == prov


def test_check_covers_names_missing_leaves(config):
    run, prov = resolution_of(config, "setup-a", S1, "task_a")
    partial = Provenance({k: v for k, v in prov.items() if k != "/run_id"})
    with pytest.raises(ConfigError, match="/run_id"):
        partial.check_covers(run)


def test_package_defaults_key_paths(config):
    _, prov = resolution_of(config, "setup-a", S1, "task_a")
    origin = prov["/settings/tasks/task_a/reward/amount_ul"].origin
    assert (origin.kind, origin.level, origin.key) == (
        "package",
        "defaults",
        "/tasks/task_a/reward/amount_ul",
    )
    assert PACKAGE_DEFAULTS["task_a"]["tasks"]["task_a"]["reward"]["amount_ul"] == 3.0


# --- state revision -------------------------------------------------------------------


def test_state_revision_leaves_out_the_marker():
    tasks = {"task_a": {"curriculum": {"levels": {"A": {"level": 3}}}}}
    plain = SubjectState(tasks=tasks)
    marked = SubjectState.model_validate(
        {
            "tasks": tasks,
            "updated": {
                "run_id": RUN_ID,
                "started_at": "2026-12-01T10:00:00+00:00",
                "revision": "x",
            },
        }
    )
    assert plain.revision() == marked.revision() == state_revision({"tasks": tasks})
    with pytest.raises(ValidationError, match="time zone"):
        SubjectState.model_validate(
            {
                "updated": {
                    "run_id": RUN_ID,
                    "started_at": "2026-12-01T10:00:00",
                    "revision": "x",
                }
            }
        )
