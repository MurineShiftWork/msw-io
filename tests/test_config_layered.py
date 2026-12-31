"""Master document: file roles and refusals, layered resolve, override report,
converter and source bundle."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from msw_plugin_api.sections import ClaimSet, SectionClaim
from pydantic import BaseModel, ConfigDict

from murineshiftwork.config import (
    ConfigError,
    RunRequest,
    UnknownNameError,
    load_config,
    resolve,
)
from murineshiftwork.config.errors import RequirementError
from murineshiftwork.config.layered import bundle, load_bundle, load_layered
from murineshiftwork.config.layered_convert import convert_fragment, convert_tree
from murineshiftwork.config.layered_resolve import contributing_files, resolve_layered
from murineshiftwork.config.provenance import ESSENTIAL_PARAMETERS, payload_leaves

RUN_ID = "00000000-0000-4000-8000-000000000001"
SUBJ = "_subj-1"
DEFAULTS = {
    "barcode": {"bits": 10, "bit_duration_s": 0.05},
    "tasks": {"task-a": {"reward_ul": 0.5, "speed": 0.1, "trials": 100}},
}
MODES = {"fast": {"tasks": {"task-a": {"trials": 50}}}}
TASK_A = {
    "requires": ["bpod"],
    "settings": {
        "reward_ul": 2.0,
        "speed": 1.0,
        "cameras": {"record": {"video": False}},
    },
    "modes": {
        "fast": {"speed": 5.0, "reward_ul": 1.0},
        "slow": {"speed": 0.5},
    },
}
SETUP_X = {
    "machine": "rig-a",
    "uses": {"bpod": "bpod-1", "box": "box-1"},
    "settings": {"barcode": {"bits": 20}},
}

TREE: dict[str, dict[str, Any]] = {
    "machines/rig-a.yaml": {
        "machines": {
            "rig-a": {
                "namespace": "msw",
                "devices": {"bpod-1": {"type": "bpod", "port": "COM1"}},
                "boxes": {"box-1": {"ports": {1: {}}}},
                "settings": {"calibration_policy": {"stale_days": 30}},
            }
        },
        "procedures": {"flush": {"settings": {"line": "valve", "cycles": 3}}},
    },
    "setups/setup-x.yaml": {
        "setups": {"setup-x": SETUP_X},
        "tasks": {
            "task-a": {
                "settings": {"reward_ul": 4.0, "barcode": {"bits": 30}},
                "modes": {"fast": {"speed": 9.0}},
            }
        },
        "procedures": {"flush": {"settings": {"line": "pump"}}},
    },
    "tasks/task-a.yaml": {"tasks": {"task-a": TASK_A}},
    "procedures/flush.yaml": {
        "procedures": {
            "flush": {
                "requires": ["bpod", "box"],
                "settings": {"open_s": 2.0, "cycles": 1},
                "presets": {"long": {"open_s": 9.0, "line": "pipe"}},
            }
        }
    },
    "subjects/subj-1.yaml": {
        "subjects": {SUBJ: {"id": "sub-0001"}},
        "tasks": {"task-a": {"settings": {"speed": 7.0}}},
    },
    "subjects/cohort.yaml": {"subjects": {"_subj-2": {}, "_subj-3": {}}},
}


def write(root: Path, files: dict[str, dict[str, Any]]) -> Path:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump({"schema_version": 3, **body}, sort_keys=False),
            encoding="utf-8",
        )
    return root


def line_of(path: Path, text: str) -> int:
    """The 1-based line of the first line of ``path`` holding ``text``."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return next(i for i, line in enumerate(lines, 1) if text in line)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    return write(tmp_path / "tree", TREE)


def session(mode: str | None = None, subject: str = SUBJ, **kw: Any) -> RunRequest:
    return RunRequest.session(
        "setup-x", subject, "task-a", mode=mode, run_id=RUN_ID, **kw
    )


def flush(preset: str | None = None) -> RunRequest:
    return RunRequest.procedure_run("setup-x", "flush", preset=preset, run_id=RUN_ID)


def resolved(config: Any, request: RunRequest | None = None, **kw: Any) -> Any:
    kw.setdefault("package_defaults", DEFAULTS)
    kw.setdefault("package_modes", MODES)
    res = resolve_layered(config, request or session(), **kw)
    res.provenance.check_covers(res.run)
    return res


def value(res: Any, pointer: str) -> Any:
    return payload_leaves(res.run)[pointer]


def origin(res: Any, pointer: str) -> tuple[str | None, int | None, str | None]:
    o = res.provenance[pointer].origin
    return o.file, o.line, o.key


def one_origin_each(res: Any) -> None:
    """Every leaf has exactly one origin: a file and line, or a label."""
    for pointer, leaf in res.provenance.items():
        o = leaf.origin
        if o.kind == "resolver":
            continue
        if o.kind == "config":
            assert o.file and o.line, pointer
        else:
            assert o.origin, pointer


def extra(tmp_path: Path, name: str, body: dict[str, Any]) -> Path:
    return write(tmp_path / "f", {name: body}) / name


def calibration(slope: float) -> dict[str, Any]:
    valve = {"calibration": {"slope": slope}}
    return {"machines": {"rig-a": {"boxes": {"box-1": {"valves": {1: valve}}}}}}


# --- file roles ------------------------------------------------------------------------


def test_an_owners_overlays_apply_to_its_runs_only(tree: Path) -> None:
    config = load_layered(tree)
    assert value(resolved(config), "/settings/tasks/task-a/speed") == 7.0
    other = resolved(config, session(subject="_subj-2"))
    assert value(other, "/settings/tasks/task-a/speed") == 1.0


def test_an_overlay_key_is_shown_as_written_in_its_file(tree: Path) -> None:
    res = resolved(load_layered(tree))
    file, line, key = origin(res, "/settings/tasks/task-a/speed")
    assert (file, key) == ("subjects/subj-1.yaml", "/tasks/task-a/settings/speed")
    assert line == line_of(tree / "subjects/subj-1.yaml", "speed: 7.0")
    assert res.provenance["/settings/tasks/task-a/speed"].level == "subject"


def test_overlays_beside_two_owners_are_refused_naming_the_file(tree: Path) -> None:
    write(
        tree,
        {
            "subjects/cohort.yaml": {
                "subjects": {"_subj-2": {}, "_subj-3": {}},
                "tasks": {"task-a": {"settings": {"speed": 2.0}}},
            }
        },
    )
    with pytest.raises(ConfigError) as err:
        load_layered(tree)
    assert str(err.value) == (
        "subjects/cohort.yaml: a file with top-level overlay sections (tasks) must "
        "define exactly one machine, setup or subject; it defines 2: "
        "subjects._subj-2, subjects._subj-3"
    )


def test_top_level_settings_need_an_owner(tree: Path) -> None:
    write(tree, {"tasks/more.yaml": {"settings": {"barcode": {"bits": 4}}}})
    with pytest.raises(ConfigError, match="tasks/more.yaml: top-level settings"):
        load_layered(tree)


def test_an_owners_settings_may_be_top_level_but_not_twice(tree: Path) -> None:
    body: dict[str, Any] = {
        "subjects": {SUBJ: {"id": "sub-0001"}},
        "settings": {"barcode": {"bits": 40}},
    }
    write(tree, {"subjects/subj-1.yaml": body})
    res = resolved(load_layered(tree))
    assert value(res, "/settings/barcode/bits") == 40
    assert origin(res, "/settings/barcode/bits")[2] == "/settings/barcode/bits"
    body["subjects"][SUBJ]["settings"] = {"barcode": {"bits": 41}}
    write(tree, {"subjects/subj-1.yaml": body})
    with pytest.raises(ConfigError, match="written twice"):
        load_layered(tree)


def test_an_overlay_nested_under_its_owner_is_refused(tree: Path) -> None:
    nested: dict[str, Any] = {"subjects": {"_subj-4": {"tasks": {"task-a": {}}}}}
    write(tree, {"subjects/subj-4.yaml": nested})
    with pytest.raises(ConfigError, match=r"subjects._subj-4.tasks: an owner's"):
        load_layered(tree)


def test_a_name_in_two_tree_files_is_refused_naming_both(tree: Path) -> None:
    write(tree, {"tasks/again.yaml": {"tasks": {"task-a": {"settings": {}}}}})
    with pytest.raises(ConfigError) as err:
        load_layered(tree)
    line = line_of(tree / "tasks/task-a.yaml", "task-a:")
    assert (
        f"tasks.task-a: defined in tasks/again.yaml:3 and tasks/task-a.yaml:{line}"
        in str(err.value)
    )


def test_many_owners_may_overlay_one_task(tree: Path) -> None:
    # setup-x and subj-1 both hold an overlay of task-a: not a second definition
    assert load_layered(tree).raw["tasks"]["task-a"]["requires"] == ["bpod"]


def test_run_comes_from_f_files_only(tree: Path, tmp_path: Path) -> None:
    write(tree, {"setups/run.yaml": {"run": {"settings": {}}}})
    with pytest.raises(ConfigError, match="belongs to the run's own -f files"):
        load_layered(tree)
    (tree / "setups/run.yaml").unlink()
    f = extra(tmp_path, "run.yaml", {"run": {"settings": {"barcode": {"bits": 50}}}})
    res = resolved(load_layered(tree, [f]))
    assert value(res, "/settings/barcode/bits") == 50
    assert res.provenance["/settings/barcode/bits"].level == "run"


# --- -f files and what no later file overrides ----------------------------------------


def test_f_files_override_the_tree_and_each_other(tree: Path, tmp_path: Path) -> None:
    def overlay(reward: float) -> dict[str, Any]:
        return {
            "setups": {"setup-x": {}},
            "tasks": {"task-a": {"settings": {"reward_ul": reward}}},
        }

    files = [
        extra(tmp_path, "a.yaml", overlay(5.0)),
        extra(tmp_path, "b.yaml", overlay(6.0)),
    ]
    res = resolved(load_layered(tree, files))
    leaf = res.provenance["/settings/tasks/task-a/reward_ul"]
    assert (leaf.origin.file, leaf.level) == ("cli:-f[1]:b.yaml", "setup")
    replaced = [(o.file, o.value) for o in leaf.overrode[:2]]
    assert replaced == [("cli:-f[0]:a.yaml", 5.0), ("setups/setup-x.yaml", 4.0)]


def test_inherit_in_an_f_file_removes_a_tree_value(tree: Path, tmp_path: Path) -> None:
    clear = {"setups": {"setup-x": {"settings": {"barcode": {"bits": "<inherit>"}}}}}
    config = load_layered(tree, [extra(tmp_path, "a.yaml", clear)])
    assert config.raw["setups"]["setup-x"]["settings"] == {"barcode": {}}
    # the setup's task overlay still sets 30; the setup's own 20 is gone
    bits = resolved(config).provenance["/settings/barcode/bits"]
    assert [o.value for o in bits.overrode] == [10]


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"setups": {"setup-x": {"id": "stp-0002"}}}, "setups.setup-x.id: an identity"),
        (
            {"setups": {"setup-x": {"machine": "rig-b"}}},
            "setups.setup-x.machine: an identity",
        ),
        ({"subjects": {SUBJ: {"id": "sub-0002"}}}, f"subjects.{SUBJ}.id: an identity"),
    ],
)
def test_an_identity_key_cannot_be_overridden(
    tree: Path, tmp_path: Path, body: dict[str, Any], message: str
) -> None:
    write(
        tree,
        {
            "setups/setup-x.yaml": {
                **TREE["setups/setup-x.yaml"],
                "setups": {"setup-x": {**SETUP_X, "id": "stp-0001"}},
            }
        },
    )
    with pytest.raises(ConfigError) as err:
        load_layered(tree, [extra(tmp_path, "id.yaml", body)])
    assert str(err.value).startswith(message)
    assert "overridden in cli:-f[0]:id.yaml:" in str(err.value)


def test_restating_an_identity_key_is_not_an_override(
    tree: Path, tmp_path: Path
) -> None:
    f = extra(tmp_path, "same.yaml", {"subjects": {SUBJ: {"id": "sub-0001"}}})
    assert load_layered(tree, [f]).document.subjects[SUBJ].id == "sub-0001"


def state(**tasks: Any) -> dict[str, Any]:
    return {"subjects": {SUBJ: {"state": {"tasks": tasks}}}}


def test_a_later_source_replaces_a_subjects_state_whole(
    tree: Path, tmp_path: Path
) -> None:
    write(tree, {"state/subj-1.yaml": state(**{"task-a": {"level": 3, "n": 1}})})
    res = resolved(load_layered(tree))
    assert payload_leaves(res.run)["/state/n"] == 1
    assert res.state_source == "state/subj-1.yaml"
    f = extra(tmp_path, "state.yaml", state(**{"task-a": {"level": 9}}))
    again = resolved(load_layered(tree, [f]))
    assert value(again, "/state/level") == 9
    assert "/state/n" not in payload_leaves(again.run)  # not merged key by key
    assert again.state_source == "cli:-f[0]:state.yaml"
    replaced = again.provenance["/state/level"].overrode
    assert [(o.file, o.value) for o in replaced] == [("state/subj-1.yaml", 3)]
    assert again.run.state_revision != res.run.state_revision


def test_state_submitted_in_a_bundle_needs_no_file(tree: Path) -> None:
    write(tree, {"state/subj-1.yaml": state(**{"task-a": {"level": 3}})})
    on_disk = resolved(load_layered(tree))
    entries = [e for e in json.loads(bundle(tree)) if e["kind"] != "state"]
    text = yaml.safe_dump({"schema_version": 3, **state(**{"task-a": {"level": 3}})})
    sha = hashlib.sha256(text.encode()).hexdigest()
    entries.append(
        {"label": "request:state", "kind": "state", "sha256": sha, "text": text}
    )
    submitted = resolved(load_bundle(entries))
    assert submitted.run.state_revision == on_disk.run.state_revision
    assert submitted.run.payload_sha256 == on_disk.run.payload_sha256
    assert submitted.state_source == "request:state"
    assert submitted.provenance["/state/level"].origin.file == "request:state"


def test_a_state_source_holds_state_only(tree: Path) -> None:
    bad = {"subjects": {SUBJ: {"state": {}, "id": "sub-0009"}}}
    write(tree, {"state/subj-1.yaml": bad})
    with pytest.raises(ConfigError, match="a state source holds state only"):
        load_layered(tree)


def test_state_cannot_be_removed_with_inherit(tree: Path, tmp_path: Path) -> None:
    write(tree, {"state/subj-1.yaml": state(**{"task-a": {"level": 3}})})
    f = extra(tmp_path, "s.yaml", {"subjects": {SUBJ: {"state": "<inherit>"}}})
    with pytest.raises(ConfigError, match="cannot be removed with <inherit>"):
        load_layered(tree, [f])


def test_a_calibration_cannot_be_overridden_by_a_config_file(
    tree: Path, tmp_path: Path
) -> None:
    write(tree, {"state/machines.rig-a.yaml": calibration(1.0)})
    config_file = calibration(2.0)
    config_file["machines"]["rig-a"]["devices"] = {"bpod-1": {"port": "COM2"}}
    with pytest.raises(
        ConfigError, match="calibration.slope: a valve calibration is measured state"
    ):
        load_layered(tree, [extra(tmp_path, "cal.yaml", config_file)])


def test_an_f_file_of_state_only_is_a_state_source(tree: Path, tmp_path: Path) -> None:
    # a run's returned state, submitted with the next run
    returned: dict[str, Any] = {
        "subjects": {SUBJ: {"state": {"tasks": {"task-a": {"level": 4}}}}}
    }
    f = extra(tmp_path, "returned.yaml", returned)
    config = load_layered(tree, [f])
    assert config.roles[f"cli:-f[0]:{f.name}"].kind == "state"
    assert config.state_sources[SUBJ] == f"cli:-f[0]:{f.name}"
    # with a setting beside it, it is a config file
    returned["subjects"][SUBJ]["settings"] = {"barcode": {"bits": 3}}
    g = extra(tmp_path, "mixed.yaml", returned)
    assert load_layered(tree, [g]).roles[f"cli:-f[0]:{g.name}"].kind == "cli"


def test_a_service_endpoint_is_refused_in_any_file(tree: Path, tmp_path: Path) -> None:
    service = {"svc": {"url": "http://example.invalid"}}
    f = extra(tmp_path, "svc.yaml", {"machines": {"rig-a": {"services": service}}})
    with pytest.raises(ConfigError, match="endpoints and tokens belong in the host"):
        load_layered(tree, [f])


def test_any_level_may_set_any_key(tree: Path, tmp_path: Path) -> None:
    # the per-level key rules of the tree loader refuse both at the subject level
    f = extra(
        tmp_path,
        "s.yaml",
        {
            "subjects": {SUBJ: {}},
            "settings": {
                "barcode": {"bits": 60},
                "hooks": {"h": {"phase": "pre_task"}},
            },
        },
    )
    res = resolved(load_layered(tree, [f]))
    assert value(res, "/settings/barcode/bits") == 60
    assert res.provenance["/settings/hooks/h/phase"].level == "subject"


def test_a_settings_block_is_still_typed(tree: Path, tmp_path: Path) -> None:
    bad = {"tasks": {"task-a": {"settings": {"barcode": {"bits": "many"}}}}}
    with pytest.raises(ConfigError, match="settings.barcode.bits"):
        load_layered(tree, [extra(tmp_path, "bad.yaml", bad)])


class _Weigh(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_g: float


WEIGH = SectionClaim("settings.hooks.weigh", _Weigh, owner="scale-hook")


def _hooks_file(tmp_path: Path, name: str, owner: dict, hooks: dict) -> Path:
    return extra(tmp_path, name, {**owner, "settings": {"hooks": hooks}})


def test_a_disabled_hook_needs_no_claim(tree: Path, tmp_path: Path) -> None:
    on = _hooks_file(
        tmp_path,
        "s.yaml",
        {"setups": {"setup-x": {}}},
        {"weigh": {"phase": "pre_task"}},
    )
    off = _hooks_file(
        tmp_path, "subj.yaml", {"subjects": {SUBJ: {}}}, {"weigh": {"enabled": False}}
    )
    # enabled and nobody claims it: a warning at load, the run's hook unchecked
    res = resolved(load_layered(tree, [on]), claims=ClaimSet())
    assert value(res, "/settings/hooks/weigh/phase") == "pre_task"
    # a later level switches it off: it needs no claim and uses none
    res = resolved(load_layered(tree, [on, off]), claims=ClaimSet.build([WEIGH]))
    assert value(res, "/settings/hooks/weigh/enabled") is False
    assert "scale-hook" not in res.run.packages


def test_an_enabled_hook_is_checked_against_its_claim_when_merged(
    tree: Path, tmp_path: Path
) -> None:
    claims = ClaimSet.build([WEIGH])
    on = _hooks_file(
        tmp_path,
        "s.yaml",
        {"setups": {"setup-x": {}}},
        {"weigh": {"phase": "pre_task"}},
    )
    with pytest.raises(ConfigError, match=r"hooks\.weigh: scale-hook"):
        resolved(load_layered(tree, [on]), claims=claims)
    # the plugin's key from a later level completes the block; phase stays core's
    target = _hooks_file(
        tmp_path, "subj.yaml", {"subjects": {SUBJ: {}}}, {"weigh": {"target_g": 1.5}}
    )
    res = resolved(load_layered(tree, [on, target]), claims=claims)
    assert value(res, "/settings/hooks/weigh/target_g") == 1.5
    assert res.provenance["/settings/hooks/weigh/phase"].level == "setup"
    wrong = _hooks_file(
        tmp_path, "w.yaml", {"subjects": {SUBJ: {}}}, {"weigh": {"target_g": "x"}}
    )
    with pytest.raises(ConfigError, match=r"hooks\.weigh: scale-hook: target_g"):
        resolved(load_layered(tree, [on, wrong]), claims=claims)


def test_a_hook_switch_is_a_boolean_at_any_level(tree: Path, tmp_path: Path) -> None:
    bad = _hooks_file(
        tmp_path, "subj.yaml", {"subjects": {SUBJ: {}}}, {"weigh": {"enabled": "no"}}
    )
    with pytest.raises(ConfigError, match=r"hooks\.weigh\.enabled"):
        load_layered(tree, [bad])


# --- layered resolve -------------------------------------------------------------------


def test_layers_follow_the_run_order(tree: Path) -> None:
    res = resolved(load_layered(tree), session("fast"))
    expect = {
        "/settings/tasks/task-a/reward_ul": (4.0, "setup"),
        "/settings/tasks/task-a/speed": (7.0, "subject"),
        "/settings/tasks/task-a/trials": (50, "mode"),
        "/settings/barcode/bits": (30, "setup"),
        "/settings/barcode/bit_duration_s": (0.05, "defaults"),
        "/settings/cameras/record/video": (False, "task"),
        "/settings/calibration_policy/stale_days": (30, "machine"),
    }
    for pointer, (want, level) in expect.items():
        assert value(res, pointer) == want, pointer
        assert res.provenance[pointer].level == level, pointer
    speed = res.provenance["/settings/tasks/task-a/speed"]
    assert [o.value for o in speed.overrode] == [9.0, 5.0, 1.0, 0.1]
    one_origin_each(res)


def test_machine_and_setup_beat_the_task_and_procedure_blocks(tree: Path) -> None:
    res = resolved(load_layered(tree))
    assert value(res, "/settings/tasks/task-a/reward_ul") == 4.0  # task: 2.0
    proc = resolve_layered(
        load_layered(tree), flush("long"), package_defaults={"open_s": 1.0}
    )
    assert value(proc, "/settings/procedures/flush/line") == "pump"  # preset: pipe
    assert value(proc, "/settings/procedures/flush/cycles") == 3  # procedure: 1
    assert value(proc, "/settings/procedures/flush/open_s") == 9.0
    assert proc.provenance["/procedure/preset"].origin.kind == "request"


def test_the_mode_comes_from_the_latest_layer_and_m_wins(
    tree: Path, tmp_path: Path
) -> None:
    write(
        tree,
        {
            "tasks/task-a.yaml": {"tasks": {"task-a": {**TASK_A, "mode": "fast"}}},
            "subjects/subj-1.yaml": {
                "subjects": {SUBJ: {}},
                "tasks": {"task-a": {"mode": "slow"}},
            },
        },
    )
    config = load_layered(tree)
    res = resolved(config)
    assert res.run.mode == "slow"
    assert res.provenance["/mode"].level == "subject"
    assert resolved(config, session("fast")).run.mode == "fast"
    f = extra(tmp_path, "m.yaml", {"run": {"tasks": {"task-a": {"mode": None}}}})
    assert resolved(load_layered(tree, [f])).run.mode is None


def test_a_mode_may_be_an_owners_own_and_must_exist(tree: Path, tmp_path: Path) -> None:
    modes = {"study": {"speed": 3.0, "trials": 3}}
    study = {"setups": {"setup-x": {}}, "tasks": {"task-a": {"modes": modes}}}
    res = resolved(
        load_layered(tree, [extra(tmp_path, "m.yaml", study)]), session("study")
    )
    assert value(res, "/settings/tasks/task-a/trials") == 3
    assert value(res, "/settings/tasks/task-a/speed") == 7.0  # the subject wins
    with pytest.raises(UnknownNameError, match="has no mode 'nope'"):
        resolved(load_layered(tree), session("nope"))


def test_a_package_task_key_may_not_use_a_core_name(tree: Path) -> None:
    bad = {"tasks": {"task-a": {"barcode": 1}}}
    with pytest.raises(ConfigError, match=r"package defaults sets task keys"):
        resolved(load_layered(tree), package_defaults=bad)
    with pytest.raises(ConfigError, match="package mode fast sets task keys"):
        resolved(load_layered(tree), package_modes={"fast": bad})


def test_ts_takes_dotted_settings_paths_and_task_keys(tree: Path) -> None:
    req = session(sets=["barcode.bit_duration_s=0.18", "reward_ul=9"])
    res = resolved(load_layered(tree), req)
    assert value(res, "/settings/barcode/bit_duration_s") == 0.18
    assert value(res, "/settings/tasks/task-a/reward_ul") == 9
    leaf = res.provenance["/settings/tasks/task-a/reward_ul"]
    assert (leaf.origin.origin, leaf.level) == ("cli:--set", "run")
    with pytest.raises(ConfigError, match="a set names no level"):
        resolved(load_layered(tree), session(sets=["setup:barcode.bits=3"]))


def test_a_request_based_on_a_stale_state_revision_is_refused(
    tree: Path, tmp_path: Path
) -> None:
    from murineshiftwork.config import StaleStateError

    state = {"subjects": {SUBJ: {"state": {"tasks": {"task-a": {"level": 2}}}}}}
    f = extra(tmp_path, "state.yaml", state)
    current = resolved(load_layered(tree, [f])).run.state_revision
    based = resolved(load_layered(tree, [f]), session(state_basis=current))
    assert based.run.state_revision == current
    # the tree's state moved on since the requester read it
    with pytest.raises(StaleStateError, match="fetch the current state"):
        resolved(load_layered(tree), session(state_basis=current))


def test_requires_and_version_come_from_the_package_unless_a_file_sets_them(
    tree: Path, tmp_path: Path
) -> None:
    res = resolved(load_layered(tree), package_requires=["bpod", "box"], task_version=2)
    assert res.run.requires == ("bpod",)  # the definition's
    assert res.provenance["/requires"].origin.file == "tasks/task-a.yaml"
    assert res.provenance["/task/version"].origin.kind == "package"
    write(tree, {"tasks/task-a.yaml": {"tasks": {"task-a": {"settings": {}}}}})
    bare = resolved(load_layered(tree), package_requires=["bpod", "box"])
    assert bare.run.requires == ("bpod", "box")
    assert bare.provenance["/requires"].origin.origin == "pkg:task-a"
    nothing = resolved(load_layered(tree)).provenance["/requires"].origin
    assert nothing.origin == "model:default"
    f = extra(tmp_path, "v.yaml", {"tasks": {"task-a": {"version": 3}}})
    with pytest.raises(ConfigError, match="declares version 3"):
        resolved(load_layered(tree, [f]), task_version=2)


def test_the_hosts_machine_must_be_the_setups(tree: Path) -> None:
    with pytest.raises(RequirementError, match="this host is machine 'rig-b'"):
        resolved(load_layered(tree), machine="rig-b")


# --- override report -------------------------------------------------------------------


def test_essential_overrides_are_reported_with_both_origins(
    tree: Path, tmp_path: Path
) -> None:
    f = extra(
        tmp_path,
        "o.yaml",
        {
            "machines": {"rig-a": {"devices": {"bpod-1": {"port": "COM9"}}}},
            "run": {"settings": {"cameras": {"record": {"video": True}}}},
        },
    )
    res = resolved(load_layered(tree, [f]), session(sets=["barcode.bits=70"]))
    found = {o.pointer: o for o in res.overrides}
    assert set(found) == {
        "/devices/bpod-1/port",
        "/settings/barcode/bits",
        "/settings/cameras/record/video",
    }
    port = found["/devices/bpod-1/port"]
    assert (port.value, port.origin.file) == ("COM9", "cli:-f[0]:o.yaml")
    assert [(o.file, o.value) for o in port.replaced] == [
        ("machines/rig-a.yaml", "COM1")
    ]
    bits = found["/settings/barcode/bits"]
    assert bits.origin.origin == "cli:--set"
    assert [o.value for o in bits.replaced] == [30, 20]  # not the package's 10
    assert "replaced 30 (setup setups/setup-x.yaml:" in bits.describe()
    assert all(p.startswith("/") for p in ESSENTIAL_PARAMETERS)


MEASURED = {
    "calibration": {
        "substance": "water",
        "measured_at": "2026-11-20T14:30:00+01:00",
        "points": [
            {"open_s": 0.01, "volume_ul": 0.6},
            {"open_s": 0.03, "volume_ul": 2},
        ],
        "fit": {"model": "linear"},
        "provenance": {"source": "migrated"},
    }
}


def test_a_calibration_is_measured_state_not_an_override(
    tree: Path, tmp_path: Path
) -> None:
    machine = TREE["machines/rig-a.yaml"]["machines"]["rig-a"]
    box = {"box-1": {**machine["boxes"]["box-1"], "valves": {1: {}}}}
    write(
        tree,
        {
            "machines/rig-a.yaml": {
                **TREE["machines/rig-a.yaml"],
                "machines": {"rig-a": {**machine, "boxes": box}},
            },
            "state/machines.rig-a.yaml": {
                "machines": {"rig-a": {"boxes": {"box-1": {"valves": {1: MEASURED}}}}}
            },
        },
    )
    port = {"machines": {"rig-a": {"devices": {"bpod-1": {"port": "COM9"}}}}}
    res = resolved(load_layered(tree, [extra(tmp_path, "o.yaml", port)]))
    substance = "/boxes/box-1/valves/1/calibration/substance"
    assert value(res, substance) == "water"
    assert res.provenance[substance].overrode  # it replaced the machine file's entry
    assert {o.pointer for o in res.overrides} == {
        "/devices/bpod-1/port",
        "/settings/barcode/bits",
    }


def test_overriding_a_package_default_is_not_reported(tree: Path) -> None:
    write(tree, {"setups/setup-x.yaml": {"setups": {"setup-x": SETUP_X}}})
    res = resolved(load_layered(tree))
    assert [o.value for o in res.provenance["/settings/barcode/bits"].overrode] == [10]
    assert res.overrides == ()


# --- the three cases -------------------------------------------------------------------


def test_tree_only_no_tree_and_mixed_give_one_origin_per_value(
    tree: Path, tmp_path: Path
) -> None:
    sets = ["barcode.bit_duration_s=0.2"]
    tree_only = resolved(load_layered(tree), session("fast", sets=sets))
    one_origin_each(tree_only)
    files = sorted(tree.rglob("*.yaml"))
    no_tree = resolved(load_layered(None, files), session("fast", sets=sets))
    one_origin_each(no_tree)
    assert payload_leaves(no_tree.run) == payload_leaves(tree_only.run)
    assert str(origin(no_tree, "/settings/tasks/task-a/speed")[0]).startswith("cli:-f[")

    overlay = extra(
        tmp_path,
        "ov.yaml",
        {
            "setups": {"setup-x": {}},
            "tasks": {"task-a": {"settings": {"reward_ul": 6.0}}},
            "run": {"settings": {"barcode": {"bits": 64}}},
        },
    )
    mixed = resolved(load_layered(tree, [overlay]), session("fast", sets=sets))
    one_origin_each(mixed)
    a, b = payload_leaves(tree_only.run), payload_leaves(mixed.run)
    assert sorted(k for k in a if a[k] != b[k]) == [
        "/payload_sha256",
        "/settings/barcode/bits",
        "/settings/tasks/task-a/reward_ul",
    ]
    replaced = mixed.provenance["/settings/tasks/task-a/reward_ul"].overrode[0]
    assert (replaced.file, replaced.value) == ("setups/setup-x.yaml", 4.0)


# --- converter -------------------------------------------------------------------------


OLD_TREE: dict[str, dict[str, Any]] = {
    "machines/rig-a.yaml": {"machines": TREE["machines/rig-a.yaml"]["machines"]},
    "setups/setup-x.yaml": {
        "setups": {
            "setup-x": {
                "machine": "rig-a",
                "uses": {"bpod": "bpod-1", "box": "box-1"},
                "settings": {
                    "barcode": {"bits": 20},
                    "tasks": {"task-a": {"reward_ul": 4.0}},
                    "by_task": {"task-a": {"cameras": {"record": {"video": True}}}},
                    "procedures": {"flush": {"line": "pump"}},
                },
            }
        }
    },
    "tasks/task-a.yaml": {
        "tasks": {
            "task-a": {
                "requires": ["bpod"],
                "settings": {
                    "barcode": {"bits": 12},
                    "tasks": {"task-a": {"speed": 1.0}},
                },
                "modes": {"slow": {"tasks": {"task-a": {"speed": 0.5}}}},
            }
        }
    },
    "procedures/flush.yaml": {
        "procedures": {"flush": {"requires": ["bpod"], "settings": {"open_s": 2.0}}}
    },
    "subjects/subj-1.yaml": {
        "subjects": {SUBJ: {"settings": {"tasks": {"task-a": {"trials": 7}}}}}
    },
}


def test_the_converter_writes_overlays_as_top_level_sections() -> None:
    [(part, new)] = convert_fragment(OLD_TREE["setups/setup-x.yaml"])
    assert part is None
    assert new["setups"]["setup-x"]["settings"] == {"barcode": {"bits": 20}}
    assert new["tasks"] == {
        "task-a": {
            "settings": {"reward_ul": 4.0, "cameras": {"record": {"video": True}}}
        }
    }
    assert new["procedures"] == {"flush": {"settings": {"line": "pump"}}}
    [(_, task)] = convert_fragment(OLD_TREE["tasks/task-a.yaml"])
    assert task["tasks"]["task-a"]["settings"] == {
        "barcode": {"bits": 12},
        "speed": 1.0,
    }
    assert task["tasks"]["task-a"]["modes"] == {"slow": {"speed": 0.5}}


def test_the_converter_splits_where_the_single_owner_rule_needs_it() -> None:
    two = {
        "subjects": {
            "_s-1": {"settings": {"tasks": {"task-a": {"trials": 1}}}},
            "_s-2": {},
        },
        "tasks": {"task-b": {"requires": []}},
    }
    parts = dict(convert_fragment(two))
    assert set(parts) == {"definitions", "_s-1", "_s-2"}
    assert parts["definitions"] == {"tasks": {"task-b": {"requires": []}}}
    assert parts["_s-1"] == {
        "subjects": {"_s-1": {}},
        "tasks": {"task-a": {"settings": {"trials": 1}}},
    }
    cohort: dict[str, Any] = {"subjects": {"_s-1": {}, "_s-2": {}}}
    assert convert_fragment(cohort) == [(None, cohort)]


def test_the_converter_refuses_a_task_key_named_like_a_core_key() -> None:
    bad = {"tasks": {"task-a": {"settings": {"tasks": {"task-a": {"sound": 1}}}}}}
    with pytest.raises(ConfigError, match="name of a core key"):
        convert_fragment(bad)


def test_a_converted_tree_resolves_as_today_but_setup_over_task(tmp_path: Path) -> None:
    old = write(tmp_path / "old", OLD_TREE)
    new = tmp_path / "new"
    done = convert_tree(old, new)
    assert (len(done.converted), done.split) == (5, {})
    for mode in (None, "slow"):
        req = RunRequest.session("setup-x", SUBJ, "task-a", mode=mode, run_id=RUN_ID)
        today = resolve(load_config(old), req, package_defaults=DEFAULTS)
        layered = resolve_layered(load_layered(new), req, package_defaults=DEFAULTS)
        a, b = payload_leaves(today.run), payload_leaves(layered.run)
        # the namespace is named by the layered config only
        assert a.pop("/namespace") is None and b["/namespace/ref"] == "msw"
        differ = sorted(k for k in a if a[k] != b[k])
        # today the task level sits above the setup; in the run order it is below
        assert differ == ["/payload_sha256", "/settings/barcode/bits"]
        assert (a["/settings/barcode/bits"], b["/settings/barcode/bits"]) == (12, 20)
        assert layered.provenance["/settings/barcode/bits"].level == "setup"


# --- source bundle ---------------------------------------------------------------------


def test_a_bundle_round_trips_values_provenance_and_hashes(tree: Path) -> None:
    text = bundle(tree)
    assert {e["kind"] for e in json.loads(text)} == {"fragment"}
    from_dir, from_bundle = load_layered(tree), load_bundle(text)
    assert from_bundle.hashes == from_dir.hashes
    a, b = resolved(from_dir, session("fast")), resolved(from_bundle, session("fast"))
    assert b.run.payload_sha256 == a.run.payload_sha256
    assert b.provenance == a.provenance


def test_a_pruned_bundle_keeps_state_and_named_definitions(tree: Path) -> None:
    state = {"tasks": {"task-a": {"level": 3}, "task-b": {"n": 1}}}
    write(tree, {"state/subj-1.yaml": {"subjects": {SUBJ: {"state": state}}}})
    config = load_layered(tree)
    res = resolved(config)
    keep = contributing_files(res, config)
    assert "state/subj-1.yaml" in keep
    assert "subjects/cohort.yaml" not in keep
    again = resolved(load_bundle(bundle(tree, only=keep)))
    assert again.provenance == res.provenance
    assert again.run.payload_sha256 == res.run.payload_sha256


def test_a_bundle_entry_needs_a_kind_and_its_hash(tree: Path) -> None:
    entries = json.loads(bundle(tree))
    entries[0]["text"] += "\n# edited\n"
    with pytest.raises(ConfigError, match="does not match its sha256"):
        load_bundle(entries)
    entries = json.loads(bundle(tree))
    del entries[0]["kind"]
    with pytest.raises(ConfigError, match="kind is None"):
        load_bundle(entries)


def test_a_bundle_keeps_the_hash_of_a_file_with_a_bom(tree: Path) -> None:
    path = tree / "tasks/task-a.yaml"
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    assert load_bundle(bundle(tree)).hashes == load_layered(tree).hashes


def test_references_without_a_tree_need_a_root(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="need a root"):
        bundle(None, [], references=["device_configs/a.yaml"])
    root = tmp_path / "refs"
    (root / "device_configs").mkdir(parents=True)
    (root / "device_configs/a.yaml").write_text("x: 1\n", encoding="utf-8")
    [entry] = json.loads(
        bundle(None, [], references=["device_configs/a.yaml"], reference_root=root)
    )
    assert (entry["label"], entry["kind"]) == ("device_configs/a.yaml", "reference")


def test_todays_loader_refuses_a_path_in_two_tree_files_by_default(
    tmp_path: Path,
) -> None:
    root = write(
        tmp_path / "t", {"tasks/a.yaml": {"tasks": {"task-a": {"version": 1}}}}
    )
    write(root, {"tasks/b.yaml": {"tasks": {"task-a": {"version": 2}}}})
    with pytest.raises(ConfigError, match="tasks.task-a.version: defined in"):
        load_config(root)
    assert load_config(root, exclusive=False).document.tasks["task-a"].version == 2


def test_todays_resolve_reports_essential_overrides_too(tmp_path: Path) -> None:
    root = write(tmp_path / "old", OLD_TREE)
    req = RunRequest.session("setup-x", SUBJ, "task-a", run_id=RUN_ID)
    res = resolve(load_config(root), req, package_defaults=DEFAULTS)
    [override] = res.overrides
    assert (override.pointer, override.value) == ("/settings/barcode/bits", 12)
    assert [o.level for o in override.replaced] == ["setup"]


def test_two_state_files_may_not_write_one_path(tree: Path) -> None:
    state = {"subjects": {SUBJ: {"state": {"tasks": {"task-a": {"level": 3}}}}}}
    write(tree, {"state/a.yaml": state, "state/b.yaml": state})
    with pytest.raises(ConfigError, match="state/a.yaml:.* and state/b.yaml:"):
        load_layered(tree)
