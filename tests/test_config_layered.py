"""Prototype master document: loader rules, overlay whitelist, layered resolve,
converter and source bundle."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from murineshiftwork.config import (
    ConfigError,
    RunRequest,
    UnknownNameError,
    load_config,
    resolve,
)
from murineshiftwork.config.layered import (
    bundle,
    contributing_files,
    load_bundle,
    load_layered,
    resolve_layered,
)
from murineshiftwork.config.layered_convert import convert_fragment, convert_tree
from murineshiftwork.config.provenance import payload_leaves

RUN_ID = "00000000-0000-4000-8000-000000000001"
SUBJ = "_subj-1"
DEFAULTS = {
    "barcode": {"bits": 10, "bit_duration_s": 0.05},
    "tasks": {"task-a": {"reward_ul": 0.5, "speed": 0.1, "trials": 100}},
}
MODES = {"fast": {"tasks": {"task-a": {"trials": 50}}}}

TREE: dict[str, dict[str, Any]] = {
    "machines/rig-a.yaml": {
        "machines": {
            "rig-a": {
                "devices": {"bpod-1": {"type": "bpod", "port": "COM1"}},
                "boxes": {"box-1": {"ports": {1: {}}}},
                "settings": {"calibration_policy": {"stale_days": 30}},
            }
        }
    },
    "setups/setup-x.yaml": {
        "setups": {
            "setup-x": {
                "machine": "rig-a",
                "uses": {"bpod": "bpod-1", "box": "box-1"},
                "settings": {"barcode": {"bits": 20}},
                "tasks": {
                    "task-a": {
                        "settings": {"reward_ul": 4.0, "barcode": {"bits": 30}},
                        "modes": {"fast": {"speed": 9.0}},
                    }
                },
                "procedures": {"flush": {"settings": {"line": "pump"}}},
            }
        }
    },
    "tasks/task-a.yaml": {
        "tasks": {
            "task-a": {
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
        }
    },
    "procedures/flush.yaml": {
        "procedures": {
            "flush": {
                "requires": ["bpod", "box"],
                "settings": {"open_s": 2.0, "cycles": 1},
                "presets": {"long": {"open_s": 9.0, "line": "valve"}},
            }
        }
    },
    "subjects/subj-1.yaml": {
        "subjects": {
            SUBJ: {"tasks": {"task-a": {"settings": {"speed": 7.0}}}},
        }
    },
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


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    return write(tmp_path / "tree", TREE)


def session(mode: str | None = None, **kw: Any) -> RunRequest:
    return RunRequest.session("setup-x", SUBJ, "task-a", mode=mode, run_id=RUN_ID, **kw)


def resolved(config: Any, request: RunRequest | None = None, **kw: Any) -> Any:
    res = resolve_layered(
        config,
        request or session(),
        package_defaults=DEFAULTS,
        package_modes=MODES,
        **kw,
    )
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


# --- loader ----------------------------------------------------------------------


def test_a_path_in_two_tree_files_is_refused_naming_both(tree: Path) -> None:
    write(
        tree,
        {
            "setups/more.yaml": {
                "setups": {"setup-x": {"settings": {"barcode": {"bits": 5}}}}
            }
        },
    )
    with pytest.raises(ConfigError) as err:
        load_layered(tree)
    message = str(err.value)
    assert "setups.setup-x.settings.barcode.bits" in message
    assert "setups/more.yaml:6" in message
    assert "setups/setup-x.yaml:10" in message


def test_a_path_below_another_files_value_is_refused(tree: Path) -> None:
    write(
        tree,
        {"setups/more.yaml": {"setups": {"setup-x": {"settings": {"barcode": 5}}}}},
    )
    with pytest.raises(ConfigError, match="defined in"):
        load_layered(tree)


def test_state_and_f_files_may_set_a_tree_path(tree: Path, tmp_path: Path) -> None:
    write(
        tree,
        {
            "state/subj-1.yaml": {
                "subjects": {SUBJ: {"state": {"tasks": {"task-a": {"n": 1}}}}}
            }
        },
    )
    extra = write(
        tmp_path / "f",
        {"a.yaml": {"setups": {"setup-x": {"settings": {"barcode": {"bits": 40}}}}}},
    )
    config = load_layered(tree, [extra / "a.yaml"])
    res = resolved(config)
    assert value(res, "/state/n") == 1
    assert (
        value(res, "/settings/barcode/bits") == 30
    )  # the setup's task block still wins


def test_the_option_on_todays_loader(tmp_path: Path) -> None:
    one = {"tasks": {"task-a": {"version": 1}}}
    root = write(tmp_path / "t", {"tasks/a.yaml": one, "tasks/b.yaml": one})
    assert load_config(root).document.tasks["task-a"].version == 1
    with pytest.raises(ConfigError, match=r"tasks/a.yaml:4 and tasks/b.yaml:4"):
        load_config(root, exclusive=True)


def test_run_is_accepted_from_f_files_only(tree: Path, tmp_path: Path) -> None:
    run = {"run": {"settings": {"barcode": {"bits": 50}}}}
    extra = write(tmp_path / "f", {"run.yaml": run})
    assert (
        value(
            resolved(load_layered(tree, [extra / "run.yaml"])), "/settings/barcode/bits"
        )
        == 50
    )
    write(tree, {"setups/run.yaml": run})
    with pytest.raises(ConfigError, match="run section belongs to the run's own -f"):
        load_layered(tree)


@pytest.mark.parametrize(
    ("files", "match"),
    [
        (
            {"setups": {"setup-x": {"tasks": {"task-a": {"requires": ["box"]}}}}},
            r"setup-x\.tasks\.task-a\.requires",
        ),
        (
            {"setups": {"setup-x": {"settings": {"tasks": {"task-a": {}}}}}},
            r"not a core settings key",
        ),
        ({"subjects": {SUBJ: {"procedures": {"flush": {}}}}}, r"_subj-1\.procedures"),
        ({"subjects": {SUBJ: {"uses": {"bpod": "x"}}}}, r"_subj-1\.uses"),
        (
            {"tasks": {"task-a": {"modes": {"slow": {"tasks": {"task-a": {}}}}}}},
            r"no overlay inside an overlay",
        ),
        (
            {
                "machines": {
                    "rig-a": {
                        "tasks": {"task-a": {"settings": {"barcode": {"bits": 3}}}}
                    }
                }
            },
            r"cannot be set at level 'machine'",
        ),
        (
            {"setups": {"setup-x": {"tasks": {"task-a": {"settings": {"sound": 1}}}}}},
            r"sound",
        ),
    ],
)
def test_the_whitelist_refuses_with_file_and_line(
    tmp_path: Path, files: dict, match: str
) -> None:
    root = write(tmp_path / "t", TREE)
    extra = write(tmp_path / "f", {"x.yaml": files})
    with pytest.raises(ConfigError, match=match):
        load_layered(root, [extra / "x.yaml"])


def test_run_cannot_hold_modes(tree: Path, tmp_path: Path) -> None:
    extra = write(
        tmp_path / "f",
        {"x.yaml": {"run": {"tasks": {"task-a": {"modes": {"fast": {}}}}}}},
    )
    with pytest.raises(ConfigError, match=r"run\.tasks\.task-a\.modes"):
        load_layered(tree, [extra / "x.yaml"])


# --- layer order -----------------------------------------------------------------


def test_layers_follow_the_run_order(tree: Path) -> None:
    res = resolved(load_layered(tree), session("fast"))
    assert value(res, "/settings/tasks/task-a/trials") == 50  # package mode
    assert value(res, "/settings/tasks/task-a/reward_ul") == 4.0  # setup over mode
    assert value(res, "/settings/tasks/task-a/speed") == 7.0  # subject over setup mode
    assert value(res, "/settings/barcode/bits") == 30  # setup task block over setup
    assert value(res, "/settings/cameras/record/video") is False  # task
    assert origin(res, "/settings/tasks/task-a/reward_ul") == (
        "setups/setup-x.yaml",
        14,
        "/setups/setup-x/tasks/task-a/settings/reward_ul",
    )
    overrode = [
        (o.level, o.value)
        for o in res.provenance["/settings/tasks/task-a/reward_ul"].overrode
    ]
    assert overrode == [("mode", 1.0), ("task", 2.0), ("defaults", 0.5)]
    one_origin_each(res)


def test_the_mode_comes_from_any_layer_and_m_wins(tree: Path, tmp_path: Path) -> None:
    write(
        tree,
        {
            "subjects/subj-1.yaml": {
                "subjects": {SUBJ: {"tasks": {"task-a": {"mode": "slow"}}}}
            }
        },
    )
    config = load_layered(tree)
    res = resolved(config)
    assert res.run.mode == "slow"
    assert origin(res, "/mode")[0] == "subjects/subj-1.yaml"
    assert resolved(config, session("fast")).run.mode == "fast"
    extra = write(
        tmp_path / "f", {"m.yaml": {"run": {"tasks": {"task-a": {"mode": "nope"}}}}}
    )
    with pytest.raises(
        UnknownNameError, match=r"no mode 'nope' \(chosen by run\.tasks\.task-a\.mode"
    ):
        resolved(load_layered(tree, [extra / "m.yaml"]))


def test_a_setup_may_define_a_mode_of_its_own(tree: Path, tmp_path: Path) -> None:
    extra = write(
        tmp_path / "f",
        {
            "m.yaml": {
                "setups": {
                    "setup-x": {
                        "tasks": {"task-a": {"modes": {"study": {"speed": 3.0}}}}
                    }
                }
            }
        },
    )
    res = resolved(load_layered(tree, [extra / "m.yaml"]), session("study"))
    assert res.run.mode == "study"
    assert value(res, "/settings/tasks/task-a/speed") == 7.0  # the subject still wins


def test_procedure_presets_take_the_same_shape(tree: Path) -> None:
    config = load_layered(tree)
    req = RunRequest.procedure_run("setup-x", "flush", preset="long", run_id=RUN_ID)
    res = resolve_layered(config, req)
    res.provenance.check_covers(res.run)
    assert value(res, "/settings/procedures/flush/open_s") == 9.0
    assert value(res, "/settings/procedures/flush/line") == "pump"  # setup over preset
    one_origin_each(res)


# --- extreme cases ---------------------------------------------------------------


def _as_one(files: dict[str, dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for body in files.values():
        for section, entries in body.items():
            out.setdefault(section, {}).update(entries)
    return out


def test_extreme_cases_give_one_origin_per_value(tree: Path, tmp_path: Path) -> None:
    ts = {"barcode": {"bit_duration_s": 0.2}}
    tree_only = resolved(load_layered(tree), session("fast", overrides=ts))
    one_origin_each(tree_only)

    single = write(tmp_path / "one", {"all.yaml": _as_one(TREE)})
    from_one = resolved(
        load_layered(None, [single / "all.yaml"]), session("fast", overrides=ts)
    )
    one_origin_each(from_one)
    assert (
        origin(from_one, "/settings/tasks/task-a/reward_ul")[0] == "cli:-f[0]:all.yaml"
    )

    split = write(
        tmp_path / "split", {rel.replace("/", "-"): body for rel, body in TREE.items()}
    )
    files = sorted(split.iterdir())
    from_split = resolved(load_layered(None, files), session("fast", overrides=ts))
    one_origin_each(from_split)

    overlay = write(
        tmp_path / "ov",
        {
            "o.yaml": {
                "setups": {
                    "setup-x": {"tasks": {"task-a": {"settings": {"reward_ul": 6.0}}}}
                },
                "run": {"settings": {"barcode": {"bits": 64}}},
            }
        },
    )
    mixed = resolved(
        load_layered(tree, [overlay / "o.yaml"]), session("fast", overrides=ts)
    )
    one_origin_each(mixed)
    assert origin(mixed, "/settings/tasks/task-a/reward_ul")[0] == "cli:-f[0]:o.yaml"
    replaced = mixed.provenance["/settings/tasks/task-a/reward_ul"].overrode[0]
    assert (replaced.file, replaced.line, replaced.value) == (
        "setups/setup-x.yaml",
        14,
        4.0,
    )
    assert value(mixed, "/settings/barcode/bits") == 64
    assert (
        mixed.provenance["/settings/barcode/bit_duration_s"].origin.origin
        == "cli:--set"
    )

    leaves = payload_leaves(tree_only.run)
    assert payload_leaves(from_one.run) == leaves
    assert payload_leaves(from_split.run) == leaves


# --- converter -------------------------------------------------------------------


OLD_TREE: dict[str, dict[str, Any]] = {
    "machines/rig-a.yaml": TREE["machines/rig-a.yaml"],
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


def test_the_converter_moves_task_blocks_under_their_owner() -> None:
    new = convert_fragment(OLD_TREE["setups/setup-x.yaml"])
    assert new["setups"]["setup-x"]["settings"] == {"barcode": {"bits": 20}}
    assert new["setups"]["setup-x"]["tasks"] == {
        "task-a": {
            "settings": {"reward_ul": 4.0, "cameras": {"record": {"video": True}}}
        }
    }
    assert new["setups"]["setup-x"]["procedures"] == {
        "flush": {"settings": {"line": "pump"}}
    }
    task = convert_fragment(OLD_TREE["tasks/task-a.yaml"])["tasks"]["task-a"]
    assert task["settings"] == {"barcode": {"bits": 12}, "speed": 1.0}
    assert task["modes"] == {"slow": {"speed": 0.5}}
    subject = convert_fragment(OLD_TREE["subjects/subj-1.yaml"])["subjects"][SUBJ]
    assert subject == {"tasks": {"task-a": {"settings": {"trials": 7}}}}


def test_the_converter_refuses_a_task_key_named_like_a_core_key() -> None:
    bad = {"tasks": {"task-a": {"settings": {"tasks": {"task-a": {"sound": 1}}}}}}
    with pytest.raises(ConfigError, match="name of a core key"):
        convert_fragment(bad)


def test_a_converted_tree_resolves_as_today_but_setup_over_task(tmp_path: Path) -> None:
    old = write(tmp_path / "old", OLD_TREE)
    new = tmp_path / "new"
    convert_tree(old, new)
    for mode in (None, "slow"):
        req = RunRequest.session("setup-x", SUBJ, "task-a", mode=mode, run_id=RUN_ID)
        today = resolve(load_config(old), req, package_defaults=DEFAULTS)
        layered = resolve_layered(load_layered(new), req, package_defaults=DEFAULTS)
        a, b = payload_leaves(today.run), payload_leaves(layered.run)
        differ = sorted(k for k in a if a[k] != b[k])
        # today the task level sits above the setup; in the run order it is below
        assert differ == ["/payload_sha256", "/settings/barcode/bits"]
        assert (a["/settings/barcode/bits"], b["/settings/barcode/bits"]) == (12, 20)
        assert layered.provenance["/settings/barcode/bits"].level == "setup"


# --- source bundle ---------------------------------------------------------------


def test_a_bundle_round_trips_values_provenance_and_hashes(tree: Path) -> None:
    write(tree, {"subjects/subj-2.yaml": {"subjects": {"_subj-2": {}}}})
    text = bundle(tree)
    from_dir, from_bundle = load_layered(tree), load_bundle(text)
    assert from_bundle.hashes == from_dir.hashes
    a, b = resolved(from_dir, session("fast")), resolved(from_bundle, session("fast"))
    assert b.run.payload_sha256 == a.run.payload_sha256
    assert b.provenance == a.provenance
    keep = contributing_files(a, from_dir)
    pruned = bundle(tree, only=keep)
    assert len(json.loads(pruned)) < len(json.loads(text))
    assert resolved(load_bundle(pruned), session("fast")).provenance == a.provenance


def test_a_bundle_entry_must_match_its_hash(tree: Path) -> None:
    entries = json.loads(bundle(tree))
    entries[0]["text"] += "\n# edited\n"
    with pytest.raises(ConfigError, match="does not match its sha256"):
        load_bundle(entries)


def test_a_bundle_keeps_the_hash_of_a_file_with_a_bom(tree: Path) -> None:
    path = tree / "tasks/task-a.yaml"
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    assert load_bundle(bundle(tree)).hashes == load_layered(tree).hashes
