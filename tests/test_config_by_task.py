"""A setup's ``by_task.<task>``: core keys scoped to one task, at the setup level."""

from __future__ import annotations

import copy

import pytest
from config_v3_support import (
    PS,
    S1,
    TREE,
    installed_rce_claim,  # noqa: F401 - autouse fixture
    resolution_of,
    settings_levels,
    tree_as_one_fragment,
)

from murineshiftwork.config import ConfigError, merge_fragments


def _config(by_task: dict, **setup_settings):
    data = copy.deepcopy(tree_as_one_fragment())
    settings = data["setups"]["setup-a"].setdefault("settings", {})
    settings.update(setup_settings)
    settings["by_task"] = by_task
    return merge_fragments([("all.yaml", data)], root=TREE)


def test_the_block_applies_to_its_task_only_at_the_setup_level() -> None:
    config = _config({"task_a": {"barcode": {"bits": 40}}}, barcode={"bits": 20})
    run, prov = resolution_of(config, "setup-a", S1, "task_a")
    assert settings_levels(run, prov)["/barcode/bits"] == (40, "setup")
    leaf = prov["/settings/barcode/bits"]
    assert leaf.origin.key == "/setups/setup-a/settings/by_task/task_a/barcode/bits"
    assert [(o.level, o.value) for o in leaf.overrode][0] == ("setup", 20)
    assert "by_task" not in run.settings


def test_the_task_level_still_beats_it() -> None:
    config = _config({"task_a": {"sound": {"reward": {"amplitude": 0.9}}}})
    run, prov = resolution_of(config, "setup-a", S1, "task_a")
    leaf = prov["/settings/sound/reward/amplitude"]
    assert leaf.level != "setup"  # the task file and the subject set it higher
    assert 0.9 in [o.value for o in leaf.overrode]


@pytest.mark.parametrize(
    ("block", "match"),
    [
        ({"task_a": {"tasks": {"task_a": {"x": 1}}}}, r"by_task\.task_a\.tasks"),
        (
            {"task_a": {"hooks": {"h": {"phase": "pre_task"}}}},
            r"by_task\.task_a\.hooks",
        ),
        ({"task_a": {"by_task": {}}}, r"by_task\.task_a\.by_task"),
    ],
)
def test_only_core_run_keys_can_be_scoped(block: dict, match: str) -> None:
    with pytest.raises(ConfigError, match=match):
        _config(block)


def test_only_a_setup_scopes_keys_to_a_task() -> None:
    data = copy.deepcopy(tree_as_one_fragment())
    machine = next(iter(data["machines"].values()))
    machine.setdefault("settings", {})["by_task"] = {"task_a": {"barcode": {"bits": 3}}}
    with pytest.raises(ConfigError, match="by_task is a setup's"):
        merge_fragments([("all.yaml", data)], root=TREE)


def test_an_unknown_task_name_is_refused() -> None:
    config = _config({"no_such_task": {"barcode": {"bits": 40}}})
    with pytest.raises(
        ConfigError, match=r"by_task names unknown tasks \['no_such_task'\]"
    ):
        resolution_of(config, "setup-a", S1, "task_a", known_tasks=["task_a", PS])


# --- every scopable key, as the level matrix tests every key ---------------------------

from test_config_level_matrix import KEYS, TASK, Tree, _put, _value  # noqa: E402

SCOPABLE = [k for k in KEYS if k.path[0] in ("barcode", "cameras", "sound")]


@pytest.mark.parametrize("key", SCOPABLE, ids=lambda k: "/".join(k.path))
def test_every_scoped_key_sits_between_the_setup_and_the_task(tmp_path, key) -> None:
    if "setup" not in key.spec.levels:
        pytest.skip("not settable at the setup level")
    tree = Tree(tmp_path / "cfg")
    tree.clear(key)
    tree.set("setup", key, key.marker(1))
    tree._edit(
        "setup", lambda node: _put(node, ("by_task", TASK, *key.path), key.marker(2))
    )

    (run, prov), _ = tree.resolve()
    assert _value(run, key) == key.marker(2)
    leaf = prov["/settings/" + "/".join(key.path)]
    assert leaf.level == "setup"
    assert f"/by_task/{TASK}/" in leaf.origin.key
    (other, _), _ = tree.resolve(task="task_a", mode=None)
    assert _value(other, key) != key.marker(2)  # never reaches another task

    if "task" in key.spec.levels:
        tree.set("task", key, key.marker(3))
        (run, prov), _ = tree.resolve()
        assert _value(run, key) == key.marker(3)
        assert key.marker(2) in [
            o.value for o in prov["/settings/" + "/".join(key.path)].overrode
        ]
