"""Refusals and markers: contained references, device types and roles, rewarded
valves, task blocks, the inherit marker, ids, subject keys and the host file."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from config_v3_support import (
    PS,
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
    INHERIT,
    ConfigError,
    ConfigValidationError,
    RequirementError,
    RunSource,
    UnknownNameError,
    UnresolvedReferenceError,
    check_subject,
    find_subject,
    load_config,
    merge_fragments,
    new_entity_id,
    resolve,
    subject_dir_of,
)
from murineshiftwork.config.layered import is_identity
from murineshiftwork.config.resolve import check_reference, file_reference_loader
from murineshiftwork.namespace import Namespace, builtin_namespace


@pytest.fixture
def config():
    return load_config(TREE, source=RunSource(revision="rev-1"))


def copy_tree(tmp_path: Path) -> Path:
    shutil.copytree(TREE, tmp_path / "cfg")
    return tmp_path / "cfg"


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


# --- contained file references ------------------------------------------------------


@pytest.mark.parametrize(
    ("reference", "match"),
    [
        ("../secrets/setup-c.yaml", "inside the config root"),
        ("device_configs/../../x.yaml", "inside the config root"),
        ("/etc/passwd", "relative to the config root"),
        ("~/x.yaml", "relative to the config root"),
        ("..\\..\\x.yaml", "'/' and no drive letter"),
        ("device_configs\\cameras\\x.yaml", "'/' and no drive letter"),
        ("D:x.yaml", "'/' and no drive letter"),
        ("C:/x.yaml", "'/' and no drive letter"),
        ("${paths.config}/x.yaml", "cannot use variables"),
        ("", "is empty"),
    ],
)
def test_reference_spellings_are_refused(reference, match):
    with pytest.raises(UnresolvedReferenceError, match=match):
        check_reference(reference)


def test_reference_outside_root_is_refused_at_resolve(tmp_path):
    cfg = copy_tree(tmp_path)
    edit(
        cfg / "machines" / "machine-b.yaml",
        "device_configs/cameras/setup-c",
        "../secrets/setup-c",
    )
    with pytest.raises(UnresolvedReferenceError, match="inside the config root"):
        run_of(load_config(cfg), "setup-c", S2, PS)


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_symlink_out_of_the_tree_is_refused(tmp_path):
    cfg = copy_tree(tmp_path)
    outside = tmp_path / "outside.yaml"
    outside.write_text("leak: 1\n", encoding="utf-8")
    target = cfg / "device_configs" / "cameras" / "setup-c.cameras.yaml"
    target.unlink()
    target.symlink_to(outside)
    with pytest.raises(UnresolvedReferenceError, match="leads outside"):
        run_of(load_config(cfg), "setup-c", S2, PS)


def test_missing_reference_is_refused(tmp_path):
    cfg = copy_tree(tmp_path)
    (cfg / "device_configs" / "cameras" / "setup-c.cameras.yaml").unlink()
    with pytest.raises(UnresolvedReferenceError, match="not found"):
        run_of(load_config(cfg), "setup-c", S2, PS)


def test_referenced_files_are_read_strictly(tmp_path):
    root = tmp_path
    (root / "a.yaml").write_text("x: 1\nx: 2\n", encoding="utf-8")
    (root / "b.json").write_text('{"x": 1, "x": 2}', encoding="utf-8")
    (root / "c.json").write_text('{"x": NaN}', encoding="utf-8")
    (root / "d.json").write_text('{"x": [1, 2.5]}', encoding="utf-8")
    load = file_reference_loader(root)
    with pytest.raises(ConfigError, match="duplicate key"):
        load("a.yaml")
    with pytest.raises(UnresolvedReferenceError, match="duplicate key"):
        load("b.json")
    with pytest.raises(UnresolvedReferenceError, match="NaN"):
        load("c.json")
    assert load("d.json") == {"x": [1, 2.5]}


# --- closed device types, roles, rewarded valves, task blocks ------------------------


def test_unknown_device_type_is_refused():
    fragment = {
        "schema_version": 3,
        "machines": {"m": {"devices": {"c": {"type": "camera", "config": "x.yaml"}}}},
    }
    with pytest.raises(ConfigValidationError, match=r"devices\.c: Input tag 'camera'"):
        merge_fragments([("f", fragment)])


@pytest.mark.parametrize("where", ["uses", "requires"])
def test_unknown_role_is_refused(where):
    if where == "uses":
        body = {"setups": {"s": {"machine": "m", "uses": {"bpodd": "b"}}}}
    else:
        body = {"tasks": {"t": {"requires": ["camera"]}}}
    with pytest.raises(ConfigValidationError, match=where):
        merge_fragments([("f", {"schema_version": 3, **body})])


def test_role_filled_by_a_device_of_the_wrong_type_is_refused(tmp_path):
    cfg = copy_tree(tmp_path)
    edit(cfg / "setups" / "setup-a.yaml", "bpod: bpod-a", "bpod: speaker-b")
    with pytest.raises(RequirementError, match="'speaker-b' as 'bpod'.*'sound'"):
        run_of(load_config(cfg), "setup-a", S1, "task_a")


def test_box_role_resolves_only_from_boxes(tmp_path):
    cfg = copy_tree(tmp_path)
    edit(cfg / "setups" / "setup-a.yaml", "box: box-a", "box: bpod-a")
    with pytest.raises(UnknownNameError, match="no box of that name"):
        run_of(load_config(cfg), "setup-a", S1, "task_a")
    edit(
        cfg / "setups" / "setup-a.yaml",
        "box: bpod-a, sound: speaker-a",
        "box: box-a, sound: box-a",
    )
    with pytest.raises(UnknownNameError, match="no device of that name"):
        run_of(load_config(cfg), "setup-a", S1, "task_a")


def box_a_override(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "box-a.yaml"
    path.write_text(
        "schema_version: 3\nmachines:\n  machine-a:\n    boxes:\n      box-a:\n" + body,
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize(
    "body",
    [
        "        valves: {6: <inherit>}\n",
        "        valves: {6: {calibration: null}}\n",
    ],
)
def test_rewarded_port_without_calibrated_valve_is_refused(tmp_path, body):
    loaded = load_config(TREE, [box_a_override(tmp_path, body)])
    with pytest.raises(RequirementError, match=r"box 'box-a'.*ports \[6\]"):
        run_of(loaded, "setup-a", S1, "task_a")


def test_calibration_without_points_is_refused(tmp_path):
    body = "        valves: {6: {calibration: {points: []}}}\n"
    with pytest.raises(ConfigValidationError, match="points"):
        load_config(TREE, [box_a_override(tmp_path, body)])


def test_calibration_measured_in_the_future_is_refused(tmp_path):
    body = "        valves: {6: {calibration: {measured_at: 2999-01-01T00:00:00Z}}}\n"
    with pytest.raises(
        ConfigValidationError, match=r"valves\.6\.calibration\.measured_at 2999-01-01"
    ):
        load_config(TREE, [box_a_override(tmp_path, body)])


def test_calibration_a_few_minutes_ahead_is_accepted(tmp_path):
    from datetime import UTC, datetime, timedelta

    at = (datetime.now(UTC) + timedelta(minutes=2)).isoformat()
    body = f"        valves: {{6: {{calibration: {{measured_at: '{at}'}}}}}}\n"
    load_config(TREE, [box_a_override(tmp_path, body)])


def test_substance_mismatches_lists_port_and_calibration_substances(tmp_path):
    body = "        ports: {6: {reward: {modality: liquid, substance: sucrose}}}\n"
    loaded = load_config(TREE, [box_a_override(tmp_path, body)])
    box = loaded.document.machines["machine-a"].boxes["box-a"]
    assert box.substance_mismatches() == [(6, "sucrose", "water")]
    assert box.uncalibrated_rewarded_ports() == []
    clean = load_config(TREE).document.machines["machine-a"].boxes["box-a"]
    assert clean.substance_mismatches() == []


def test_calibration_policy_fit_model_is_a_known_model(tmp_path):
    from murineshiftwork.config.settings import CalibrationPolicy

    assert CalibrationPolicy(fit_model="linear").fit_model == "linear"
    with pytest.raises(ValueError, match="fit_model"):
        CalibrationPolicy(fit_model="quadratic")


def test_port_without_a_liquid_reward_needs_no_valve(tmp_path):
    body = (
        "        ports: {7: {reward: {modality: solid, substance: pellet}}, 9: {}}\n"
        "        valves: {7: <inherit>}\n"
    )
    run = run_of(
        load_config(TREE, [box_a_override(tmp_path, body)]), "setup-a", S1, "task_a"
    )
    assert run.boxes["box-a"]["ports"]["7"]["reward"]["modality"] == "solid"
    assert "7" not in run.boxes["box-a"]["valves"]


def test_legacy_water_flag_is_refused():
    fragment = {
        "schema_version": 3,
        "machines": {"m": {"boxes": {"k": {"ports": {1: {"water": True}}}}}},
    }
    with pytest.raises(ConfigValidationError, match="water"):
        merge_fragments([("f", fragment)])


def test_misspelled_task_block_is_refused(tmp_path):
    cfg = copy_tree(tmp_path)
    edit(
        cfg / "subjects" / f"{S2}.yaml",
        "task_a: {curriculum: {enabled: false}}",
        "task_aa: {curriculum: {enabled: false}}",
    )
    with pytest.raises(UnknownNameError, match=r"subjects\.prj002\.settings.*task_aa"):
        run_of(load_config(cfg), "setup-c", S2, PS)


def test_task_block_of_an_installed_task_is_accepted(config):
    req = request(
        "setup-a", S1, "task_a", overrides={"tasks": {"other_task": {"x": 1}}}
    )
    with pytest.raises(UnknownNameError, match="other_task"):
        resolve(config, req)
    run = resolve(config, req, known_tasks=["other_task"]).run
    assert set(run.settings["tasks"]) == {"task_a"}


def test_unknown_running_task_is_refused_when_tasks_are_known(config):
    with pytest.raises(UnknownNameError, match="unknown task 'nosuch'"):
        resolve(config, request("setup-a", S1, "nosuch"), known_tasks=["task_a"])


def test_unscoped_task_settings_are_refused():
    fragment = {
        "schema_version": 3,
        "subjects": {S1: {"settings": {"task": {"reward": 2}}}},
    }
    with pytest.raises(ConfigValidationError, match="settings.tasks"):
        merge_fragments([("f", fragment)])


# --- null is a value; the inherit marker ---------------------------------------------


def test_null_is_a_value_at_every_level(config):
    run, prov = resolution_of(
        config,
        "setup-c",
        S2,
        PS,
        overrides={
            "barcode": {"bit_duration_s": None},
            "tasks": {PS: {"new_key": None}},
        },
    )
    levels = settings_levels(run, prov)
    assert levels["/barcode/bit_duration_s"] == (None, "run")
    assert levels[f"/tasks/{PS}/new_key"] == (None, "run")


def test_null_from_a_later_file_replaces(tmp_path):
    override = tmp_path / "override.yaml"
    override.write_text(
        f"schema_version: 3\nsubjects:\n  {S1}:\n    settings:\n"
        "      sound: {reward: {frequency_hz: null}}\n",
        encoding="utf-8",
    )
    run, prov = resolution_of(load_config(TREE, [override]), "setup-a", S1, "task_a")
    assert run.settings["sound"]["reward"]["frequency_hz"] is None
    assert prov["/settings/sound/reward/frequency_hz"].file == (
        "cli:-f[0]:override.yaml"
    )


def test_inherit_in_a_later_file_shows_the_level_below(tmp_path):
    override = tmp_path / "override.yaml"
    override.write_text(
        f"schema_version: 3\nsubjects:\n  {S1}:\n    settings:\n"
        "      sound: {reward: {kind: <inherit>, amplitude: <inherit>}}\n"
        "machines:\n  machine-a:\n    boxes:\n      box-b: <inherit>\n",
        encoding="utf-8",
    )
    loaded = load_config(TREE, [override])
    assert "box-b" not in loaded.document.machines["machine-a"].boxes
    run, prov = resolution_of(loaded, "setup-a", S1, "task_a")
    levels = settings_levels(run, prov)
    assert levels["/sound/reward/kind"] == ("noise", "task")
    assert levels["/sound/reward/amplitude"] == (0.15, "task")
    assert levels["/sound/reward/duration_s"] == (0.1, "subject")
    assert "<inherit>" not in run.to_json()


def test_inherit_at_the_run_level_keeps_the_level_below(config):
    run, prov = resolution_of(
        config,
        "setup-a",
        S1,
        "task_a",
        overrides={"sound": {"reward": {"frequency_hz": INHERIT}}, "absent": INHERIT},
    )
    levels = settings_levels(run, prov)
    assert levels["/sound/reward/frequency_hz"] == (10000, "subject")
    assert "/absent" not in levels


def test_inherit_marker_cannot_be_a_list_item():
    settings = {"tasks": {"t": {"x": [INHERIT]}}}
    fragment = {"schema_version": 3, "tasks": {"t": {"settings": settings}}}
    with pytest.raises(ConfigError, match="list item"):
        merge_fragments([("f", fragment)])


# --- ids and subject keys ---------------------------------------------------------------


def test_entity_ids_are_checked_and_unique():
    def frag(**body):
        return [("f", {"schema_version": 3, **body})]

    with pytest.raises(ConfigValidationError, match="'mch-' followed by"):
        merge_fragments(frag(machines={"m": {"id": "dev-12345678"}}))
    with pytest.raises(ConfigValidationError, match="'box-' followed by"):
        merge_fragments(frag(machines={"m": {"boxes": {"k": {"id": "box-UPPER"}}}}))
    with pytest.raises(ConfigValidationError, match="used by both"):
        merge_fragments(
            frag(
                setups={
                    "a": {"id": "stp-1234", "machine": "m"},
                    "b": {"id": "stp-1234", "machine": "m"},
                }
            )
        )


@pytest.mark.parametrize("kind", ["machine", "setup", "box", "device", "subject"])
def test_new_entity_ids_validate(kind):
    entity_id = new_entity_id(kind)
    from murineshiftwork.config.ids import check_entity_id

    assert check_entity_id(entity_id, kind) == entity_id
    assert new_entity_id(kind) != entity_id


MSW = builtin_namespace()


def _checked(key, identity=None):
    loaded = merge_fragments(_subject(key, identity or {}))
    return check_subject(key, loaded.document.subjects[key], MSW)


@pytest.mark.parametrize("key", ["abc-1", "1abc", "abc", "abc001-m0001", "abc001_0001"])
def test_a_key_that_is_no_subject_id_of_the_namespace_is_refused(key):
    with pytest.raises(ValueError, match="is not a subject id"):
        _checked(key)


def test_a_folder_name_as_key_is_refused_with_the_fields_to_write():
    with pytest.raises(ValueError) as err:
        _checked("abc001_m0001_001")
    assert "is a folder name of namespace msw@4.4; the key is the subject id: " in str(
        err.value
    )
    assert "abc001: {identity: {animal_id: 'm0001', tag_id: '001'}}" in str(err.value)


@pytest.mark.parametrize("key", ["a b", "a__b", "a/b"])
def test_a_key_that_is_no_path_component_is_refused_on_load(key):
    with pytest.raises(ConfigValidationError, match="subject key"):
        merge_fragments(_subject(key, {}))


@pytest.mark.parametrize("key", ["abc001", "abc003", "_test_subject"])
def test_subject_ids_and_test_subject_keys_load(key):
    body = {} if key.startswith("_") else {"identity": {"animal_id": "m0001"}}
    loaded = merge_fragments([("f", {"schema_version": 3, "subjects": {key: body}})])
    assert key in loaded.document.subjects


# --- the host file is not read at resolve ------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "schema_version: 3\nmachine: machine-a\npaths: {secrets: /x}\n",
        "schema_version: 3\nserver: https://example.invalid\n",
        "schema_version: 3\nsecrets: {tok: {env: TOKEN}}\n",
    ],
)
def test_host_file_is_refused_as_a_fragment(tmp_path, text):
    host = tmp_path / "host.yaml"
    host.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError, match="belong to the host file"):
        load_config(TREE, [host])


def test_secret_definitions_are_refused_in_the_config():
    fragment = {
        "schema_version": 3,
        "machines": {"m": {"secrets": {"tok": {"file": "${paths.secrets}/tok"}}}},
    }
    with pytest.raises(ConfigValidationError, match="secrets"):
        merge_fragments([("f", fragment)])


# --- subject identity ---------------------------------------------------------------------


def _subject(key, identity):
    return [("f", {"schema_version": 3, "subjects": {key: {"identity": identity}}})]


def test_namespace_fields_load_and_build_the_folder_name():
    identity = {"animal_id": "m2000345", "tag_id": "078", "ear_tag": "XYZ-1"}
    loaded = merge_fragments(_subject("abc012", identity))
    got = loaded.document.subjects["abc012"].identity
    assert got.fields() == identity  # strings as given, leading zeros kept
    assert subject_dir_of("abc012", got) == "abc012_m2000345_078"
    del identity["tag_id"]
    got = merge_fragments(_subject("abc012", identity)).document.subjects["abc012"]
    assert subject_dir_of("abc012", got.identity) == "abc012_m2000345"


@pytest.mark.parametrize(
    ("identity", "match"),
    [
        ({}, r"identity\.animal_id is required by namespace msw@4\.4"),
        ({"animal_id": "2000345"}, "animal_id '2000345' does not match"),
        ({"animal_id": "m2000345", "tag_id": "07_8"}, "tag_id '07_8' does not match"),
        ({"animal_id": "m2000345", "tag_id": 78}, "tag_id 78 is not a string"),
    ],
)
def test_identity_fields_are_checked_against_the_namespace(identity, match):
    with pytest.raises(ValueError, match=match):
        _checked("abc012", identity)


def test_a_subject_id_field_in_identity_is_refused_on_load():
    identity = {"animal_id": "m2000345", "subject_id": "abc012"}
    with pytest.raises(
        ConfigValidationError,
        match="subject_id: the subject's key is its subject id; remove the field",
    ):
        merge_fragments(_subject("abc012", identity))


def test_a_subject_id_field_in_the_entry_is_refused():
    fragment = {
        "schema_version": 3,
        "subjects": {"abc012": {"subject_id": "abc012", "identity": {}}},
    }
    with pytest.raises(ConfigValidationError, match="key is its subject id"):
        merge_fragments([("f", fragment)])


def test_test_subjects_need_no_ids_and_carry_none():
    assert _checked("_bench") == "_bench"
    with pytest.raises(ValueError, match="a test subject has no animal_id"):
        _checked("_bench", {"animal_id": "m1"})


def _subjects(**entries):
    return [("f", {"schema_version": 3, "subjects": entries})]


@pytest.mark.parametrize("alias", ["abc002", "x-1"])
def test_an_alias_naming_another_subject_is_refused(alias):
    entries = {
        "abc001": {"identity": {"animal_id": "m0001", "aliases": [alias]}},
        "abc002": {"identity": {"animal_id": "m0002", "aliases": ["x-1"]}},
    }
    with pytest.raises(ConfigValidationError, match=f"alias '{alias}' already names"):
        merge_fragments(_subjects(**entries))


def test_an_alias_that_is_another_subjects_folder_name_is_refused_on_lookup():
    entries = {
        "abc001": {"identity": {"animal_id": "m0001", "aliases": ["abc002_m0002"]}},
        "abc002": {"identity": {"animal_id": "m0002"}},
    }
    subjects = merge_fragments(_subjects(**entries)).document.subjects
    with pytest.raises(
        UnknownNameError,
        match=r"subject name 'abc002_m0002' names subjects \['abc001', 'abc002'\] "
        r"under namespace msw@4\.4",
    ):
        find_subject(subjects, "abc002_m0002", MSW)
    assert find_subject(subjects, "abc002", MSW).folder == "abc002_m0002"


def test_animal_and_tag_ids_need_not_be_unique():
    same = {"animal_id": "m0001", "tag_id": "001"}
    loaded = merge_fragments(
        _subjects(abc001={"identity": same}, abc002={"identity": same})
    )
    assert set(loaded.document.subjects) == {"abc001", "abc002"}


def test_find_subject_by_key_folder_name_or_alias():
    entries = {
        "abc001": {
            "identity": {"animal_id": "m0001", "tag_id": "001", "aliases": ["a1"]}
        },
        "_bench": {},
    }
    subjects = merge_fragments(_subjects(**entries)).document.subjects
    found = [
        find_subject(subjects, name)
        for name in ("abc001", "abc001_m0001_001", "a1", "_bench")
    ]
    assert [(m.key, m.folder, m.kind) for m in found] == [
        ("abc001", "abc001_m0001_001", "key"),
        ("abc001", "abc001_m0001_001", "folder"),
        ("abc001", "abc001_m0001_001", "alias"),
        ("_bench", "_bench", "key"),
    ]
    with pytest.raises(
        UnknownNameError,
        match=r"no subject 'abc001_m0001_002' .*"
        r"nearest: abc001 \(abc001_m0001_001\)",
    ):
        find_subject(subjects, "abc001_m0001_002")


@pytest.mark.parametrize(
    ("service", "key"),
    [
        ({"url": "https://example.invalid"}, "url"),
        ({"token": {"secret": "tok"}}, "token"),
        ({"auth": {"secret": "tok"}}, "auth"),
        ({"opts": {"url": "x"}}, "opts.url"),
    ],
)
def test_service_endpoints_and_tokens_are_refused_in_the_config(service, key):
    fragment = {
        "schema_version": 3,
        "machines": {"m": {"services": {"lw": service}}},
    }
    with pytest.raises(
        ConfigValidationError,
        match=rf"machines\.m\.services\.lw\.{key}: endpoints and tokens belong in "
        r"the host file \(~/.msw-machine.yaml\) or --host-set, not the config",
    ):
        merge_fragments([("f", fragment)])


def test_service_block_without_endpoints_is_accepted():
    fragment = {
        "schema_version": 3,
        "machines": {"m": {"services": {"lw": {}, "oe": {"rate_hz": 3}}}},
    }
    merge_fragments([("f", fragment)])


def test_service_endpoint_in_an_extra_file_is_refused(tmp_path):
    extra = tmp_path / "extra.yaml"
    extra.write_text(
        "schema_version: 3\nmachines:\n  machine-a:\n    services:\n"
        "      labwatch: {url: 'https://example.invalid'}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigValidationError, match=r"services\.labwatch\.url"):
        load_config(TREE, [extra])


MINIMAL_SPEC = {
    "name": "minimal",
    "version": "1.0",
    "hierarchy": ["subject", "session", "acquisition"],
    "levels": {
        "subject": {"template": "{subject}", "regex": "(?P<subject>[\\w\\-]+)"},
        "session": {
            "template": "{subject}__{datetime}",
            "regex": "(?P<subject>.+)__(?P<datetime>.+)",
        },
        "acquisition": {
            "template": "{subject}__{datetime}__{acq_type}",
            "regex": "(?P<subject>.+)__(?P<datetime>.+)__(?P<acq_type>.+)",
        },
    },
}


def test_a_namespace_without_subject_fields_needs_only_the_key():
    minimal = Namespace.from_content(MINIMAL_SPEC, source="test")
    subjects = merge_fragments(
        _subjects(**{"mouse-1": {"identity": {"project": "p"}}})
    ).document.subjects
    assert check_subject("mouse-1", subjects["mouse-1"], minimal) == "mouse-1"
    match = find_subject(subjects, "mouse-1", minimal)
    assert (match.key, match.folder, match.kind) == ("mouse-1", "mouse-1", "key")
    assert (minimal.key, dict(minimal.fields)) == ("", {})
    # the built-in namespace refuses the same key
    with pytest.raises(ValueError, match="is not a subject id"):
        check_subject("mouse-1", subjects["mouse-1"], MSW)


def test_every_identity_field_but_the_descriptive_ones_is_an_identity_key():
    assert is_identity(("subjects", "s", "identity", "animal_id"))
    assert is_identity(("subjects", "s", "identity", "any_lab_field"))
    assert not is_identity(("subjects", "s", "identity", "project"))
    assert not is_identity(("subjects", "s", "identity", "aliases", "0"))
