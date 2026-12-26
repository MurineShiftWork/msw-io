"""Edits people make to a tree, and what each does to the runs.

Each test copies the example tree, makes one kind of edit and checks the outcome:
an error naming the file, or runs that differ exactly as intended.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_v3_support import (
    PACKAGE_DEFAULTS,
    PACKAGES,
    PS,
    S1,
    S2,
    TASK_VERSIONS,
    TREE,
    installed_rce_claim,  # noqa: F401 - autouse fixture
    request,
)
from pydantic import ValidationError

from murineshiftwork.config import ConfigError, load_config, resolve
from murineshiftwork.config.introspect import load_tree
from murineshiftwork.config.request import parse_set


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    root = tmp_path / "cfg"
    shutil.copytree(TREE, root)
    return root


def _read(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8").split("---\n", 1)[1])


def _write(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\n" + yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def _run(root: Path, setup="setup-c", subject=S2, task=PS, extra=(), **kw: Any):
    config = load_config(root, extra)
    return resolve(
        config,
        request(setup, subject, task, **kw),
        package_defaults=PACKAGE_DEFAULTS[task],
        task_version=TASK_VERSIONS[task],
        package_versions=PACKAGES,
    )


# --- serial ports -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ports", "message"),
    [
        ({"port": "COM9", "port_by_path": "pci-0:1"}, "exactly one"),
        ({}, "exactly one"),
    ],
)
def test_a_serial_device_has_exactly_one_port(tree, ports, message):
    path = tree / "machines" / "machine-a.yaml"
    data = _read(path)
    bpod = data["machines"]["machine-a"]["devices"]["bpod-a"]
    bpod.pop("port")
    bpod.update(ports)
    _write(path, data)
    _, issues = load_tree(tree)
    [issue] = [i for i in issues if i.severity == "error"]
    assert message in issue.message
    assert issue.file == "machines/machine-a.yaml"


def test_port_by_path_is_refused_on_windows(tree):
    path = tree / "machines" / "machine-a.yaml"
    data = _read(path)
    bpod = data["machines"]["machine-a"]["devices"]["bpod-a"]
    bpod.pop("port")
    bpod["port_by_path"] = "pci-0000-usb-0:1.1:1.0"
    _write(path, data)
    with pytest.raises(ConfigError, match="Linux bus path"):
        load_config(tree)


@pytest.mark.parametrize("device", ["speaker-1", "cams-1"])
def test_a_device_without_a_serial_port_refuses_one(tree, device):
    path = tree / "machines" / "machine-b.yaml"
    data = _read(path)
    data["machines"]["machine-b"]["devices"][device]["port"] = "COM1"
    _write(path, data)
    _, issues = load_tree(tree)
    assert any(i.code == "unknown-key" and i.pointer.endswith("/port") for i in issues)


# --- devices renamed or removed -----------------------------------------------------


def test_a_renamed_device_leaves_the_setup_pointing_nowhere(tree):
    path = tree / "machines" / "machine-b.yaml"
    data = _read(path)
    devices = data["machines"]["machine-b"]["devices"]
    devices["bpod-main"] = devices.pop("bpod-1")
    _write(path, data)
    loaded, issues = load_tree(tree)
    [dangling] = [i for i in issues if i.code == "unknown-entity"]
    assert (dangling.severity, dangling.pointer) == (
        "warning",
        "/setups/setup-c/uses/bpod",
    )
    assert dangling.file == "setups/setup-c.yaml" and dangling.line
    assert loaded is not None  # other setups still run
    with pytest.raises(ConfigError, match="bpod-1"):
        _run(tree)
    _run(tree, "setup-a", S1, "task_a")
    before = _run(TREE).run.payload_sha256
    setup = tree / "setups" / "setup-c.yaml"
    sdata = _read(setup)
    sdata["setups"]["setup-c"]["uses"]["bpod"] = "bpod-main"
    _write(setup, sdata)
    after = _run(tree).run
    assert after.payload_sha256 != before  # the device's name is part of the run
    assert "bpod-main" in after.devices


def test_a_deleted_machine_file_is_an_unknown_machine(tree):
    (tree / "machines" / "machine-a.yaml").unlink()
    with pytest.raises(ConfigError, match="machine-a"):
        _run(tree, "setup-a", S1, "task_a")


# --- modes from later files ---------------------------------------------------------


def test_a_mode_added_in_an_extra_file_resolves_with_its_provenance(tree, tmp_path):
    extra = tmp_path / "late.yaml"
    _write(
        extra,
        {
            "schema_version": 3,
            "tasks": {PS: {"modes": {"late": {"tasks": {PS: {"n_max_trials": 42}}}}}},
        },
    )
    run, provenance = _run(tree, extra=[extra], mode="late")
    assert run.settings["tasks"][PS]["n_max_trials"] == 800  # the subject still wins
    origin = provenance[f"/settings/tasks/{PS}/n_max_trials"]
    assert ("mode", 42) in [(o.level, o.value) for o in origin.overrode]
    assert any(o.file == "cli:-f[0]:late.yaml" for o in origin.overrode)


def test_an_extra_file_overrides_a_mode_value(tree, tmp_path):
    extra = tmp_path / "late.yaml"
    _write(
        extra,
        {
            "schema_version": 3,
            "tasks": {
                PS: {
                    "modes": {"habituation": {"tasks": {PS: {"reward_amount_ul": 3.5}}}}
                }
            },
        },
    )
    run, _ = _run(tree, subject=S1, extra=[extra], mode="habituation")
    assert run.settings["tasks"][PS]["reward_amount_ul"] == 3.5


def test_the_last_of_several_extra_files_wins(tree, tmp_path):
    files = []
    for n, bits in enumerate((7, 9)):
        f = tmp_path / f"x{n}.yaml"
        _write(
            f,
            {
                "schema_version": 3,
                "setups": {"setup-c": {"settings": {"barcode": {"bits": bits}}}},
            },
        )
        files.append(f)
    run, provenance = _run(tree, extra=files)
    assert run.settings["barcode"]["bits"] == 9
    assert provenance["/settings/barcode/bits"].origin.file == "cli:-f[1]:x1.yaml"
    run, _ = _run(tree, extra=files[::-1])
    assert run.settings["barcode"]["bits"] == 7


# --- subject state ------------------------------------------------------------------


def test_written_state_wins_over_the_subject_file(tree):
    subject = tree / "subjects" / f"{S2}.yaml"
    data = _read(subject)
    data["subjects"][S2]["state"] = {
        "tasks": {PS: {"stage": 1}, "task_a": {"stage": 9}}
    }
    _write(subject, data)
    first = _run(tree)
    assert first.run.state == {"stage": 1}
    _write(
        tree / "state" / f"{S2}.yaml",
        {
            "schema_version": 3,
            "subjects": {S2: {"state": {"tasks": {PS: {"stage": 3}}}}},
        },
    )
    second = _run(tree)
    assert second.run.state == {"stage": 3}  # another task's state stays out
    origin = second.provenance["/state/stage"].origin
    assert (origin.level, origin.file) == ("state", f"state/{S2}.yaml")
    assert second.run.state_revision != first.run.state_revision
    # state is outside the payload hash; the state revision identifies it
    assert second.run.payload_sha256 == first.run.payload_sha256


def test_state_may_not_hold_settings(tree):
    _write(
        tree / "state" / f"{S2}.yaml",
        {"schema_version": 3, "subjects": {S2: {"settings": {"barcode": {"bits": 3}}}}},
    )
    loaded, issues = load_tree(tree)
    assert loaded is None
    assert any(i.file == f"state/{S2}.yaml" for i in issues)


# --- --set at levels ----------------------------------------------------------------


@pytest.mark.parametrize("level", ["mode", "defaults", "state", "run"])
def test_set_refuses_levels_it_cannot_target(level):
    with pytest.raises(ConfigError, match="unknown level"):
        parse_set(f"{level}:barcode.bits=7")


def test_a_level_set_is_beaten_by_a_higher_level(tree):
    run, provenance = _run(tree, sets=["setup:cameras.record.video=false"])
    # task_b's task level sets video: true, above the setup
    assert run.settings["cameras"]["record"]["video"] is True
    assert provenance["/settings/cameras/record/video"].origin.level == "task"
    run, _ = _run(tree, sets=["cameras.record.video=false"])
    assert run.settings["cameras"]["record"]["video"] is False


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("barcode.bit_duration_s=1", 1),
        ("barcode.bit_duration_s=1.0", 1.0),
        ("cameras.record.cameras=[face]", ["face"]),
    ],
)
def test_set_values_keep_their_yaml_type(tree, text, value):
    run, _ = _run(tree, sets=[text])
    node: Any = run.settings
    for part in text.split("=")[0].split("."):
        node = node[part]
    if isinstance(value, list):
        node = list(node)
    assert node == value
    assert type(node) is type(value)


@pytest.mark.parametrize("text", ['barcode.bits="7"', "barcode.bits=seven"])
def test_a_set_value_of_the_wrong_type_is_refused(tree, text):
    with pytest.raises((ConfigError, ValidationError)):
        _run(tree, sets=[text])


# --- package defaults ---------------------------------------------------------------


def test_package_defaults_with_an_unknown_key_are_refused(tree):
    config = load_config(tree)
    defaults = {**PACKAGE_DEFAULTS[PS], "barcod": {"bits": 3}}
    with pytest.raises(ConfigError, match="barcod"):
        resolve(
            config,
            request("setup-c", S2, PS),
            package_defaults=defaults,
            task_version=TASK_VERSIONS[PS],
            package_versions=PACKAGES,
        )
