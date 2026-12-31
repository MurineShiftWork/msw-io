"""Config schema minor versions: ``3`` and ``"3.<minor>"`` in tree files, ``-f``
files, host files and bundles; newer minors refused in one line."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from murineshiftwork.config import RunRequest, SchemaVersionError
from murineshiftwork.config import schema as schema_mod
from murineshiftwork.config.errors import ConfigError
from murineshiftwork.config.host import parse_host_file
from murineshiftwork.config.layered import bundle, load_bundle, load_layered
from murineshiftwork.config.layered_resolve import resolve_layered
from murineshiftwork.config.loader import check_fragment
from murineshiftwork.config.run import ResolvedRun
from murineshiftwork.config.schema import schema_minor
from murineshiftwork.session_model.session import ConfigRef

RUN_ID = "00000000-0000-4000-8000-000000000001"
SUBJ = "_subj-1"
TOO_NEW = (
    "{label}: schema 3.1 needs a newer msw (this one reads up to 3.0); upgrade msw"
)

TREE: dict[str, dict[str, Any]] = {
    "machines/rig-a.yaml": {
        "machines": {
            "rig-a": {
                "namespace": "msw",
                "devices": {"bpod-1": {"type": "bpod", "port": "COM1"}},
                "boxes": {"box-1": {"ports": {1: {}}}},
            }
        }
    },
    "setups/setup-x.yaml": {
        "setups": {
            "setup-x": {"machine": "rig-a", "uses": {"bpod": "bpod-1", "box": "box-1"}}
        }
    },
    "tasks/task-a.yaml": {
        "tasks": {"task-a": {"requires": ["bpod"], "settings": {"speed": 1.0}}}
    },
    "subjects/subj-1.yaml": {"subjects": {SUBJ: {"id": "sub-0001"}}},
}


def write(root: Path, files: dict[str, dict[str, Any]], version: Any = 3) -> Path:
    for rel, body in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump({"schema_version": version, **body}, sort_keys=False),
            encoding="utf-8",
        )
    return root


def set_version(path: Path, version: str) -> None:
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    assert lines[0].startswith("schema_version:")
    path.write_text(f"schema_version: {version}\n" + "".join(lines[1:]), "utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    return write(tmp_path / "tree", TREE)


def resolved(config: Any) -> Any:
    request = RunRequest.session("setup-x", SUBJ, "task-a", run_id=RUN_ID)
    return resolve_layered(config, request).run


# --- the version value -----------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "minor"),
    [(3, 0), ("3.0", 0), (4, None), ("4.0", None), (2, None), (None, None)],
)
def test_a_version_reads_as_its_minor_or_not_schema_3(version, minor):
    assert schema_minor(version, "f.yaml") == minor


def test_a_newer_minor_is_refused_in_one_line():
    with pytest.raises(SchemaVersionError) as exc:
        schema_minor("3.1", "f.yaml")
    assert str(exc.value) == TOO_NEW.format(label="f.yaml")


@pytest.mark.parametrize(
    ("version", "hint"),
    [
        ("3.x", "malformed"),
        ("4", "malformed"),
        ("3", "malformed"),
        ("3.01", "malformed"),
        ("3.1.0", "malformed"),
        (3.1, "is a number"),
        (3.0, "is a number"),
    ],
)
def test_a_malformed_version_is_refused_in_one_line(version, hint):
    with pytest.raises(SchemaVersionError, match=hint) as exc:
        schema_minor(version, "f.yaml")
    assert "\n" not in str(exc.value)
    assert str(exc.value).startswith("f.yaml: ")


# --- tree files and -f files -----------------------------------------------------


@pytest.mark.parametrize("version", ["3", '"3.0"', "'3.0'"])
def test_a_tree_of_3_or_3_0_loads_at_minor_0(tree: Path, version: str):
    for path in tree.rglob("*.yaml"):
        set_version(path, version)
    config = load_layered(tree)
    assert (config.schema_minor, config.schema_version) == (0, "3.0")
    assert resolved(config).config_schema_minor == 0


def test_a_tree_file_of_a_newer_minor_is_refused_before_validation(tree: Path):
    path = tree / "machines/rig-a.yaml"
    body = yaml.safe_load(path.read_text(encoding="utf-8"))
    body["machines"]["rig-a"]["boxes"]["box-1"]["ports"][1] = {"delivery": "pump"}
    path.write_text(yaml.safe_dump(body, sort_keys=False), encoding="utf-8")
    set_version(path, '"3.1"')
    with pytest.raises(SchemaVersionError) as exc:
        load_layered(tree)
    assert str(exc.value) == TOO_NEW.format(label="machines/rig-a.yaml")


def test_an_f_file_of_a_newer_minor_is_refused(tree: Path, tmp_path: Path):
    extra = write(tmp_path / "run", {"over.yaml": {"run": {"settings": {}}}})
    set_version(extra / "over.yaml", '"3.1"')
    with pytest.raises(SchemaVersionError, match=r"over\.yaml: schema 3\.1 needs"):
        load_layered(tree, [extra / "over.yaml"])


def test_the_whole_file_loader_reads_minors_too():
    assert check_fragment({"schema_version": "3.0", "tasks": {}}, "t.yaml") == {
        "tasks": {}
    }
    with pytest.raises(SchemaVersionError) as exc:
        check_fragment({"schema_version": "3.1"}, "t.yaml")
    assert str(exc.value) == TOO_NEW.format(label="t.yaml")


def test_mixed_minors_give_the_highest_outside_the_hash(
    tree: Path, monkeypatch: pytest.MonkeyPatch
):
    before = resolved(load_layered(tree))
    monkeypatch.setattr(schema_mod, "SCHEMA_MINOR", 2)
    set_version(tree / "tasks/task-a.yaml", '"3.1"')
    set_version(tree / "setups/setup-x.yaml", '"3.0"')
    config = load_layered(tree)
    assert (config.schema_minor, config.schema_version) == (1, "3.1")
    run = resolved(config)
    assert run.config_schema_minor == 1
    assert run.payload_sha256 == before.payload_sha256
    assert ResolvedRun.from_json(run.to_json()).config_schema_minor == 1


# --- resolved run -----------------------------------------------------------------


def test_a_resolved_run_of_a_newer_minor_is_refused(tree: Path):
    data = json.loads(resolved(load_layered(tree)).to_json())
    data["config_schema_minor"] = 1
    with pytest.raises(SchemaVersionError) as exc:
        ResolvedRun.from_json(json.dumps(data))
    assert str(exc.value) == TOO_NEW.format(label="resolved run")
    del data["config_schema_minor"]  # a payload written before minors
    assert ResolvedRun.from_json(json.dumps(data)).config_schema_minor == 0


def test_the_session_records_the_config_minor():
    ref = ConfigRef(payload_sha256="0" * 64, run_id=RUN_ID)
    assert (ref.schema_version, ref.schema_minor) == (3, 0)


# --- host file --------------------------------------------------------------------


@pytest.mark.parametrize("version", [3, "3.0"])
def test_a_host_file_reads_3_and_3_0(version):
    assert parse_host_file({"schema_version": version, "machine": "m"}).machine == "m"


def test_a_host_file_of_a_newer_minor_is_refused():
    with pytest.raises(SchemaVersionError) as exc:
        parse_host_file({"schema_version": "3.1", "machine": "m"}, "host.yaml")
    assert str(exc.value) == TOO_NEW.format(label="host.yaml")


@pytest.mark.parametrize("version", [4, "4.0", "3.x"])
def test_a_host_file_of_another_major_or_malformed_is_refused(version):
    with pytest.raises(SchemaVersionError):
        parse_host_file({"schema_version": version, "machine": "m"}, "host.yaml")


# --- bundle -----------------------------------------------------------------------


def test_bundle_entries_carry_their_version(tree: Path, monkeypatch):
    monkeypatch.setattr(schema_mod, "SCHEMA_MINOR", 1)
    set_version(tree / "tasks/task-a.yaml", '"3.1"')
    entries = json.loads(bundle(tree))
    versions = {e["label"]: e["schema_version"] for e in entries}
    assert versions["tasks/task-a.yaml"] == "3.1"
    assert versions["machines/rig-a.yaml"] == "3.0"
    assert load_bundle(entries).schema_minor == 1


def test_a_bundle_entry_of_a_newer_minor_is_refused_before_parsing(tree: Path):
    entries = json.loads(bundle(tree))
    entry = next(e for e in entries if e["label"] == "tasks/task-a.yaml")
    entry["schema_version"] = "3.1"
    entry["text"] = "{ not yaml"
    entry["sha256"] = hashlib.sha256(entry["text"].encode()).hexdigest()
    with pytest.raises(SchemaVersionError) as exc:
        load_bundle(entries)
    assert str(exc.value) == TOO_NEW.format(label="tasks/task-a.yaml")


def test_a_bundle_entry_version_must_match_its_text(tree: Path):
    entries = json.loads(bundle(tree))
    entries[0]["schema_version"] = "4.0"
    with pytest.raises(SchemaVersionError, match="reads 3 only"):
        load_bundle(entries)
    entries = json.loads(bundle(tree))
    entries[0]["text"] = entries[0]["text"].replace(
        "schema_version: 3", "schema_version: '3.0'", 1
    )
    entries[0]["sha256"] = hashlib.sha256(entries[0]["text"].encode()).hexdigest()
    load_bundle(entries)  # 3 and "3.0" are one version
    for entry in entries:
        entry.pop("schema_version", None)  # a bundle written before versions
    assert load_bundle(entries).schema_minor == 0


def test_a_bundle_entry_version_differing_from_its_text_is_refused(
    tree: Path, monkeypatch
):
    monkeypatch.setattr(schema_mod, "SCHEMA_MINOR", 1)
    entries = json.loads(bundle(tree))
    entries[0]["schema_version"] = "3.1"
    with pytest.raises(
        ConfigError, match=r"schema_version 3\.1 differs from the file's 3\.0"
    ):
        load_bundle(entries)
