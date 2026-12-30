"""Config model v3: loader, resolver and the resolved run payload.

The example tree in ``tests/data/config_v3`` has two machines, four setups, two tasks
with modes and three subjects. The full payloads of the example runs are kept as golden
files; set ``MSW_REGEN_GOLDEN=1`` to rewrite them after an intended change.
"""

from __future__ import annotations

import json
import os
import shutil

import pytest
import yaml
from config_v3_support import (
    GOLDEN,
    PS,
    RUN_ID,
    S1,
    S2,
    TREE,
    installed_rce_claim,  # noqa: F401 - autouse fixture
    request,
    resolution_of,
    run_of,
    settings_levels,
)

from murineshiftwork.config import (
    ConfigDocument,
    ConfigError,
    ConfigValidationError,
    RequirementError,
    ResolvedRun,
    RunSource,
    SchemaVersionError,
    UnknownNameError,
    UnresolvedReferenceError,
    load_config,
    merge_fragments,
    resolve,
)


@pytest.fixture
def config():
    return load_config(TREE, source=RunSource(revision="rev-1"))


def check_golden(name: str, run: ResolvedRun) -> None:
    path = GOLDEN / f"{name}.json"
    text = run.to_json(indent=2) + "\n"
    if os.environ.get("MSW_REGEN_GOLDEN"):
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert json.loads(text) == json.loads(path.read_text(encoding="utf-8"))


# --- loader ------------------------------------------------------------------


def test_loader_reads_sections_in_order(config):
    assert config.files[:2] == ["machines/machine-a.yaml", "machines/machine-b.yaml"]
    assert config.files[-1] == f"subjects/{S2}.yaml"
    assert [f.split("/")[0] for f in config.files] == sorted(
        (f.split("/")[0] for f in config.files),
        key=["machines", "setups", "tasks", "procedures", "subjects"].index,
    )
    assert set(config.document.setups) == {"setup-a", "setup-b", "setup-c", "setup-d"}
    assert config.sources[("setups", "setup-a", "machine")] == "setups/setup-a.yaml"
    assert config.document.machines["machine-a"].boxes["box-a"].valves[2].calibration


def test_extra_file_wins_and_is_labelled(tmp_path):
    outside = tmp_path / "override.yaml"
    outside.write_text(
        "schema_version: 3\nmachines: {machine-b: {os: linux-test}}\n",
        encoding="utf-8",
    )
    loaded = load_config(TREE, [outside])
    assert loaded.document.machines["machine-b"].os == "linux-test"
    assert loaded.sources[("machines", "machine-b", "os")] == "cli:-f[0]:override.yaml"


def test_merge_replaces_subtree_and_its_provenance():
    loaded = merge_fragments(
        [
            ("a", _task_settings({"x": {"y": 1}})),
            ("b", _task_settings({"x": [1, 2]})),
            ("c", {"schema_version": 3, "tasks": {"t": {"settings": {}}}}),
        ]
    )
    assert loaded.document.tasks["t"].settings == {"tasks": {"t": {"x": [1, 2]}}}
    assert loaded.sources == {("tasks", "t", "settings", "tasks", "t", "x"): "b"}


def _task_settings(block):
    return {"schema_version": 3, "tasks": {"t": {"settings": {"tasks": {"t": block}}}}}


@pytest.mark.parametrize("version", [None, 2, 4, "3", 3.0, True])
def test_loader_refuses_other_schema_versions(tmp_path, version):
    shutil.copytree(TREE, tmp_path / "cfg")
    bad = tmp_path / "cfg" / "setups" / "setup-a.yaml"
    data = yaml.safe_load(bad.read_text(encoding="utf-8"))
    if version is None:
        del data["schema_version"]
    else:
        data["schema_version"] = version
    bad.write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(SchemaVersionError, match=r"setups/setup-a\.yaml"):
        load_config(tmp_path / "cfg")


def test_loader_refuses_unknown_keys_and_names_the_file():
    with pytest.raises(ConfigError, match="unknown top-level keys"):
        merge_fragments([("f", {"schema_version": 3, "machinez": {}})])
    fragment = {"schema_version": 3, "setups": {"s": {"machine": "m", "usess": {}}}}
    with pytest.raises(ConfigValidationError, match=r"setups\.s\.usess.*\(in f2\)"):
        merge_fragments([("f2", fragment)])


def test_devices_keep_type_specific_fields(config):
    stage = config.document.machines["machine-b"].devices["stage-1"]
    assert stage.type == "stage_tower"
    assert stage.axes["x"].id == 11


# --- resolver: the three example runs ------------------------------------------


def test_setup_a_s1_task_a(config):
    run, prov = resolution_of(config, "setup-a", S1, "task_a")
    assert settings_levels(run, prov) == {
        "/barcode/bit_duration_s": (0.035, "defaults"),
        "/barcode/bits": (20, "defaults"),
        "/sound/reward/kind": ("tone", "subject"),
        "/sound/reward/frequency_hz": (10000, "subject"),
        "/sound/reward/duration_s": (0.1, "subject"),
        "/sound/reward/amplitude": (0.1, "subject"),
        "/tasks/task_a/curriculum/enabled": (True, "task"),
        "/tasks/task_a/curriculum/defaults/reward/final_plateau": (3.0, "subject"),
        "/tasks/task_a/reward_perturbation/enabled": (True, "subject"),
        "/tasks/task_a/reward_perturbation/target": ("position", "subject"),
        "/tasks/task_a/reward_perturbation/distribution/4": (
            ({"amount_ul": 50.0, "probability": 0.02},),
            "subject",
        ),
        "/tasks/task_a/reward/amount_ul": (3.0, "defaults"),
        "/calibration_policy/stale_days": (180, "setup"),
    }
    assert run.machine.name == "machine-a"
    assert run.machine.id == "mch-a0000001"
    assert run.setup.id == "stp-a0000001"
    assert run.subject.name == S1
    assert run.subject.id == "sub-00000001"
    assert run.task.name == "task_a"
    assert run.task.version == 3
    assert run.uses == {"bpod": "bpod-a", "box": "box-a", "sound": "speaker-a"}
    assert set(run.devices) == {"bpod-a", "speaker-a"}
    assert run.devices["bpod-a"]["id"] == "dev-a0000011"
    assert set(run.boxes) == {"box-a"}
    assert run.state == {"curriculum": {"level": 12, "updated": "2026-10-16T16:59:47"}}
    assert run.secrets_required == ()
    assert run.source == RunSource(revision="rev-1")
    assert run.run_id == RUN_ID
    prov = prov
    assert prov["/settings/tasks/task_a/curriculum/enabled"].file == "tasks/task_a.yaml"
    assert prov["/settings/barcode/bits"].file is None
    assert prov["/boxes/box-a/valves/2/calibration/points"].file == (
        "machines/machine-a.yaml"
    )
    assert prov["/state/curriculum/level"].file == f"subjects/{S1}.yaml"
    check_golden("setup-a__s1__task_a", run)


def test_setup1_s2_task_b_habituation_with_override(config):
    overrides = {"tasks": {PS: {"n_max_trials": 100}}}
    run, prov = resolution_of(
        config, "setup-c", S2, PS, mode="habituation", overrides=overrides
    )
    levels = settings_levels(run, prov)
    # A subject wins over a mode; the run wins over both.
    assert levels[f"/tasks/{PS}/reward_amount_ul"] == (2.5, "subject")
    assert levels[f"/tasks/{PS}/n_max_trials"] == (100, "run")
    assert levels[f"/tasks/{PS}/probabilities"] == (((100, 99), (99, 100)), "mode")
    assert levels[f"/tasks/{PS}/min_block_length"] == (20, "task")
    assert levels["/barcode/bit_duration_s"] == (0.1, "setup")
    assert levels["/barcode/bits"] == (20, "defaults")
    assert levels["/cameras/record/video"] == (True, "task")
    assert levels["/cameras/record/cameras"] == (("face", "body"), "subject")
    assert levels["/cameras/failure"] == ("continue", "setup")
    assert levels["/hooks/weigh_subject/phase"] == ("post_task", "setup")
    assert len(levels) == 20
    # Option (b): the subject's task_a block does not reach this task.
    assert set(run.settings["tasks"]) == {PS}
    mode_src = prov[f"/settings/tasks/{PS}/probabilities"]
    assert mode_src.file == "tasks/task_b.yaml"
    assert prov[f"/settings/tasks/{PS}/n_max_trials"].file is None
    # Referenced camera config is inlined, with its hash and source.
    config = run.devices["cams-1"]["groups"][0]["settings"]["config"]
    assert config["file"] == "device_configs/cameras/setup-c.cameras.yaml"
    assert set(config["content"]["cameras"]) == {"face", "body"}
    assert len(config["content_sha256"]) == 64
    at = "/devices/cams-1/groups/0/settings/config"
    src = prov[f"{at}/content/cameras/face/fps"]
    assert src.file == "device_configs/cameras/setup-c.cameras.yaml"
    assert prov[f"{at}/file"].file == ("machines/machine-b.yaml")
    assert run.secrets_required == ()
    assert set(run.devices) == {"bpod-1", "stage-1", "scale-1", "speaker-1", "cams-1"}
    check_golden("setup-c__s2__task_b__habituation", run)


def test_the_hash_covers_a_referenced_file_by_content_not_path(config):
    from murineshiftwork.config.canonical import sha256_hex
    from murineshiftwork.config.run import hash_view

    run, _ = resolution_of(config, "setup-c", S2, PS, mode="habituation")
    payload = run.model_dump(mode="json")
    assert sha256_hex(hash_view(payload)) == run.payload_sha256
    config_at = payload["devices"]["cams-1"]["groups"][0]["settings"]["config"]
    config_at["file"] = "/elsewhere/device_configs/cameras/setup-c.cameras.yaml"
    assert sha256_hex(hash_view(payload)) == run.payload_sha256
    config_at["content"]["cameras"]["face"]["fps"] += 1
    assert sha256_hex(hash_view(payload)) != run.payload_sha256


def test_setup_a_refuses_task_b_without_cameras(config):
    with pytest.raises(RequirementError, match=r"\['cameras'\].*setup 'setup-a'"):
        run_of(config, "setup-a", S2, PS)


def test_payload_has_no_file_references(config):
    run = run_of(config, "setup-c", S2, PS)
    assert '"config":"device_configs' not in run.to_json()
    with pytest.raises(UnresolvedReferenceError):
        resolve(config.document, request("setup-c", S2, PS))


@pytest.mark.parametrize(
    ("setup", "subject", "mode", "match"),
    [
        ("nosuch", S1, None, "unknown setup"),
        ("setup-a", "prj009_m0009", None, "unknown subject"),
        ("setup-a", S1, "nosuch", "no mode 'nosuch'"),
    ],
)
def test_unknown_names(config, setup, subject, mode, match):
    with pytest.raises(UnknownNameError, match=match):
        resolve(config, request(setup, subject, "task_a", mode=mode))


def test_bare_document_resolves_without_files(config):
    doc = ConfigDocument.model_validate(config.document.model_dump(mode="json"))
    run, prov = resolve(doc, request("setup-a", S1, "task_a"))
    assert all(src.file is None for src in prov.values())
    assert run.settings["tasks"]["task_a"]["curriculum"]["enabled"] is True


def test_source_id_prefixes_provenance_and_packages_are_recorded():
    loaded = load_config(TREE, source=RunSource(kind="git", id="configs"))
    run, prov = resolution_of(loaded, "setup-a", S1, "task_a")
    src = prov["/settings/calibration_policy/stale_days"]
    assert src.file == "configs:setups/setup-a.yaml"
    assert run.packages == {"msw-io": "0.0.0", "task-package": "1.0.0"}
    assert run.source.kind == "git"


def test_installed_msw_io_version_is_recorded(config):
    run = run_of(config, "setup-a", S1, "task_a", package_versions={"t": "1"})
    assert run.packages["t"] == "1"
    assert run.packages["msw-io"]
