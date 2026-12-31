"""The namespace a run uses: named by the machine or setup, replaceable by a later
file, checked before the run resolves, carried and recorded outside the hash."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from test_config_layered import TREE, extra, resolved, session, write

from murineshiftwork.config import ConfigError, ConfigValidationError
from murineshiftwork.config.layered import (
    bundle,
    load_bundle,
    load_layered,
    referenced_files,
)
from murineshiftwork.config.layered_resolve import run_namespace
from murineshiftwork.namespace import (
    Namespace,
    NamespaceError,
    builtin_namespace,
    generate_session_paths,
    load_namespace,
)

MINIMAL = {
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


def _tree(tmp_path: Path, machine_ns: Any = "msw", setup_ns: Any = None) -> Path:
    files = copy.deepcopy(TREE)
    rig = files["machines/rig-a.yaml"]["machines"]["rig-a"]
    rig.pop("namespace", None)
    if machine_ns is not None:
        rig["namespace"] = machine_ns
    if setup_ns is not None:
        files["setups/setup-x.yaml"]["setups"]["setup-x"]["namespace"] = setup_ns
    files["subjects/mouse.yaml"] = {
        "subjects": {"mouse-1": {}, "abc001": {"identity": {"animal_id": "m0001"}}}
    }
    return write(tmp_path / "tree", files)


def _spec(path: Path, content: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(content, sort_keys=False), encoding="utf-8")
    return path


def test_a_run_whose_setup_and_machine_name_no_namespace_is_refused(tmp_path):
    config = load_layered(_tree(tmp_path, machine_ns=None))
    with pytest.raises(ConfigError) as err:
        resolved(config)
    assert str(err.value) == (
        "setup 'setup-x' and machine 'rig-a' name no namespace; set "
        "setups.setup-x.namespace or machines.rig-a.namespace (built-in: msw)"
    )


def test_the_machines_namespace_is_carried_and_recorded_outside_the_hash(tmp_path):
    res = resolved(load_layered(_tree(tmp_path)))
    ns = res.run.namespace
    msw = builtin_namespace()
    assert (ns.ref, ns.name, ns.version, ns.source) == (
        "msw",
        "msw",
        "4.4",
        "builtin:msw",
    )
    assert ns.sha256 == msw.sha256
    assert json.loads(res.run.to_json())["namespace"]["content"] == msw.content
    assert res.provenance["/namespace/ref"].origin.file == "machines/rig-a.yaml"
    again = resolved(load_layered(_tree(tmp_path / "b", machine_ns="msw@4.4")))
    assert again.run.namespace.ref == "msw@4.4"
    assert again.run.payload_sha256 == res.run.payload_sha256


def test_the_setups_namespace_beats_the_machines_and_is_reported(tmp_path):
    root = _tree(tmp_path, setup_ns="namespaces/minimal.yaml")
    _spec(root / "setups" / "namespaces" / "minimal.yaml", MINIMAL)
    res = resolved(load_layered(root), session(subject="mouse-1"))
    ns = res.run.namespace
    assert (ns.ref, ns.name, ns.source) == (
        "namespaces/minimal.yaml",
        "minimal",
        "setups/namespaces/minimal.yaml",
    )
    found = {o.pointer: o for o in res.overrides}
    ref = found["/namespace/ref"]
    assert ref.origin.file == "setups/setup-x.yaml"
    assert [(o.file, o.value) for o in ref.replaced] == [("machines/rig-a.yaml", "msw")]
    content = res.provenance["/namespace/content/version"].origin
    assert content.file == "setups/namespaces/minimal.yaml"


def test_a_later_f_file_replaces_the_namespace(tmp_path):
    root = _tree(tmp_path)
    f = extra(
        tmp_path, "ns.yaml", {"setups": {"setup-x": {"namespace": "minimal.yaml"}}}
    )
    _spec(f.parent / "minimal.yaml", MINIMAL)
    config = load_layered(root, [f])
    choice = run_namespace(config, "setup-x")
    assert choice.namespace.label == "minimal@1.0"
    assert choice.file == str((f.parent / "minimal.yaml").resolve())
    res = resolved(config, session(subject="mouse-1"))
    assert res.run.namespace.name == "minimal"
    paths = generate_session_paths(
        "mouse-1",
        "task-a",
        tmp_path / "data",
        printout=False,
        namespace=choice.namespace,
    )
    assert paths["session_folder_relative"].split("/")[0] == "mouse-1"
    assert paths["namespace"]["name"] == "minimal"


def test_the_subject_is_checked_against_the_runs_namespace_first(tmp_path):
    config = load_layered(_tree(tmp_path))
    with pytest.raises(ConfigError, match="subject key 'mouse-1' is not a subject id"):
        resolved(config, session(subject="mouse-1"))
    res = resolved(config, session(subject="abc001"))
    assert res.run.subject.name == "abc001"


@pytest.mark.parametrize(
    ("content", "match"),
    [
        ([1, 2], "a spec is a mapping, found list"),
        ({**MINIMAL, "version": 1}, "no version"),
        ({k: v for k, v in MINIMAL.items() if k != "levels"}, "no levels"),
        (
            {**MINIMAL, "subject_dir": {"id_field": "sid", "template": "{a}_{b}"}},
            "subject_dir.id_field 'sid' is not a template field",
        ),
    ],
)
def test_a_malformed_spec_is_refused_in_one_line(tmp_path, content, match):
    root = _tree(tmp_path, setup_ns="ns/bad.yaml")
    _spec(root / "setups" / "ns" / "bad.yaml", content)
    with pytest.raises(ConfigError, match=match) as err:
        resolved(load_layered(root), session(subject="mouse-1"))
    assert "\n" not in str(err.value)
    assert str(err.value).startswith(
        "setups.setup-x.namespace: namespace setups/ns/bad.yaml: "
    )


@pytest.mark.parametrize(
    ("ref", "match"),
    [
        ("msw@4.3", "this msw ships msw@4.4"),
        ("other", "not a built-in"),
    ],
)
def test_an_unknown_builtin_is_refused(ref, match):
    with pytest.raises(NamespaceError, match=match):
        load_namespace(ref)


@pytest.mark.parametrize("ref", ["Msw", "/abs/ns.yaml", "a b"])
def test_a_malformed_reference_is_refused_on_load(tmp_path, ref):
    root = _tree(tmp_path, setup_ns=ref)
    with pytest.raises(ConfigValidationError):
        load_layered(root)


def test_a_bundle_carries_the_spec_file_and_resolves_alike(tmp_path):
    root = _tree(tmp_path, setup_ns="../namespaces/minimal.yaml")
    _spec(root / "namespaces" / "minimal.yaml", MINIMAL)
    text = bundle(root, references=referenced_files(load_layered(root)))
    kinds = {e["label"]: e["kind"] for e in json.loads(text)}
    assert kinds["namespaces/minimal.yaml"] == "reference"
    a = resolved(load_layered(root), session(subject="mouse-1"))
    b = resolved(load_bundle(text), session(subject="mouse-1"))
    assert b.run.namespace == a.run.namespace
    assert b.run.payload_sha256 == a.run.payload_sha256


def test_carried_content_of_a_shipped_version_must_match_it(tmp_path):
    config = load_layered(_tree(tmp_path))
    carried = {**MINIMAL, "name": "msw", "version": builtin_namespace().version}
    with pytest.raises(ConfigError, match="differs from the msw@"):
        run_namespace(config, "setup-x", builtins={"msw": carried})


def test_carried_content_equal_to_the_shipped_spec_is_the_builtin(tmp_path):
    config = load_layered(_tree(tmp_path))
    shipped = builtin_namespace()
    carried = json.loads(json.dumps(dict(shipped.content)))
    choice = run_namespace(config, "setup-x", builtins={"msw": carried})
    assert choice.namespace.source == "builtin:msw"
    assert choice.namespace.sha256 == shipped.sha256


def test_carried_content_of_another_version_is_recorded_as_bundle(tmp_path):
    config = load_layered(_tree(tmp_path))
    carried = {**MINIMAL, "name": "msw", "version": "9.9"}
    choice = run_namespace(config, "setup-x", builtins={"msw": carried})
    assert choice.namespace.source == "bundle:msw"
    assert choice.namespace.sha256 != builtin_namespace().sha256
    assert dict(choice.namespace.fields) == {}


def test_carried_content_must_have_the_version_the_reference_pins():
    with pytest.raises(NamespaceError, match="carried spec is version 9.9"):
        load_namespace("msw@4.4", builtins={"msw@4.4": {**MINIMAL, "version": "9.9"}})


def _with_subject_dir(template: str) -> dict[str, Any]:
    return {
        **MINIMAL,
        "subject_dir": {"id_field": "subject_id", "template": template},
    }


@pytest.mark.parametrize(
    "template",
    [
        "{subject_id}/../../ESCAPED_{subject_id}",
        "..{subject_id}",
        "{subject_id}\\x",
        "C:{subject_id}",
    ],
)
def test_a_subject_dir_template_that_leaves_one_folder_is_refused(template):
    with pytest.raises(NamespaceError, match="must build one folder name"):
        Namespace.from_content(_with_subject_dir(template), source="test")


@pytest.mark.parametrize("linked_to", ["../x", "a/b", "..", "a\\b"])
def test_a_session_folder_that_is_not_one_folder_name_is_refused(tmp_path, linked_to):
    with pytest.raises(ValueError, match="not a single folder name"):
        generate_session_paths(
            "abc001", "task-a", tmp_path, linked_to=linked_to, printout=False
        )


def test_a_level_template_that_leaves_the_data_folder_is_refused(tmp_path):
    spec = copy.deepcopy(MINIMAL)
    spec["levels"]["session"]["template"] = "{subject}/../../{datetime}"
    ns = Namespace.from_content(spec, source="test")
    with pytest.raises(ValueError, match="not a single folder name"):
        generate_session_paths(
            "abc001", "task-a", tmp_path, namespace=ns, printout=False
        )


def test_a_namespace_without_subject_rule_builds_the_key():
    minimal = Namespace.from_content(MINIMAL, source="test")
    assert minimal.subject_dir("mouse-1", {"animal_id": "x"}) == "mouse-1"
    assert minimal.split_subject_dir("mouse-1") == ("mouse-1", {})
    assert minimal.subject_ids("mouse-1", {}) == {"subject": "mouse-1"}
    with pytest.raises(ValueError, match="not a folder name component"):
        minimal.check_subject_id("a/b")


def test_an_owners_own_namespace_is_read_without_a_run(tmp_path):
    from murineshiftwork.config.layered_resolve import owner_namespace

    root = _tree(tmp_path, setup_ns="../namespaces/minimal.yaml")
    _spec(root / "namespaces" / "minimal.yaml", MINIMAL)
    config = load_layered(root)
    assert owner_namespace(config, "machines", "rig-a").namespace.label == "msw@4.4"
    assert (
        owner_namespace(config, "setups", "setup-x").file == "namespaces/minimal.yaml"
    )
    assert owner_namespace(config, "setups", "nope") is None
