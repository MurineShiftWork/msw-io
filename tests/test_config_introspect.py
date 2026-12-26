"""Introspection: collected issues, explain, the key catalogue and templates."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml
from config_v3_support import (
    PACKAGE_DEFAULTS,
    PS,
    S1,
    S2,
    TREE,
    installed_rce_claim,  # noqa: F401 - autouse fixture
    request,
)

from murineshiftwork.config import ConfigError
from murineshiftwork.config.introspect import (
    explain,
    key_catalogue,
    load_tree,
    overlay,
    spec_for,
    template,
    validate_tree,
)


def _copy(tmp_path: Path) -> Path:
    root = tmp_path / "cfg"
    shutil.copytree(TREE, root)
    return root


def test_clean_tree_loads_with_warnings_only():
    loaded, issues = load_tree(TREE)
    assert loaded is not None
    assert {i.severity for i in issues} == {"warning"}
    labwatch = next(i for i in issues if i.pointer.endswith("/services/labwatch"))
    assert (labwatch.code, labwatch.file) == ("unclaimed", "machines/machine-a.yaml")
    assert labwatch.line


def test_every_problem_is_collected_with_file_and_line(tmp_path):
    root = _copy(tmp_path)
    (root / "setups" / "broken.yaml").write_text("schema_version: 3\nsetups: [\n")
    (root / "setups" / "old.yaml").write_text("schema_version: 2\nsetups: {}\n")
    subject = root / "subjects" / "prj001_m0001.yaml"
    text = subject.read_text().replace(
        "      sound:", "      barcode: {bits: 8}\n      sound:"
    )
    subject.write_text(
        text.replace(
            "    id: sub-00000001\n", "    id: sub-00000001\n    colour: red\n"
        )
    )
    loaded, issues = load_tree(root)
    assert loaded is None
    by_code = {i.code: i for i in issues}
    assert by_code["syntax"].file == "setups/broken.yaml"
    assert by_code["schema-version"].file == "setups/old.yaml"
    unknown = by_code["unknown-key"]
    assert unknown.pointer == f"/subjects/{S1}/colour"
    assert unknown.line == 6
    level = by_code["level-not-allowed"]
    assert level.pointer == f"/subjects/{S1}/settings/barcode/bits"
    assert level.file == f"subjects/{S1}.yaml"
    assert level.line == 9


def test_requests_are_resolved_and_their_errors_collected():
    issues = validate_tree(
        TREE,
        requests=[
            request("setup-c", S2, PS),
            request("setup-a", S2, PS),
            request("nosuch", S1, "task_a"),
        ],
    )
    errors = [
        (i.code, i.message.split(":")[0]) for i in issues if i.severity == "error"
    ]
    assert errors == [
        ("requirement", f"session setup=setup-a subject={S2} task={PS}"),
        ("unknown-name", f"session setup=nosuch subject={S1} task=task_a"),
    ]


def test_explain_follows_a_leaf_through_the_levels():
    loaded, _ = load_tree(TREE)
    [trace] = explain(
        loaded,
        request("setup-c", S2, PS),
        "/settings/barcode/bit_duration_s",
        package_defaults=PACKAGE_DEFAULTS[PS],
    )
    assert trace.value == 0.1
    assert (trace.winner.level, trace.winner.file) == ("setup", "setups/setup-c.yaml")
    assert [(o.level, o.value) for o in trace.overrode] == [("defaults", 0.035)]
    assert trace.spec is not None and "subject" not in trace.spec.levels
    subtree = explain(loaded, request("setup-c", S2, PS), "/settings/barcode")
    assert {t.pointer for t in subtree} == {"/settings/barcode/bit_duration_s"}
    with pytest.raises(ConfigError, match="no value at"):
        explain(loaded, request("setup-c", S2, PS), "/settings/nothing")


def test_catalogue_lists_core_devices_and_claims():
    rows = {r.pointer: r for r in key_catalogue()}
    bits = rows["/settings/barcode/bits"]
    assert (bits.type, bits.claimant) == ("integer", "core")
    assert "subject" not in bits.levels and "setup" in bits.levels
    assert rows["/settings/cameras/failure"].enum == ("raise", "continue", "abort")
    assert "/machines/*/devices/*[type=stage_tower]/axes/*/id" in rows
    rce = rows[
        "/machines/*/devices/*[type=cameras]/groups/*[backend=rce]/settings/config"
    ]
    assert rce.claimant == "msw-rce 0.0.0"
    assert spec_for("/settings/sound/reward/kind", rows.values()).enum == (
        "tone",
        "noise",
    )


def test_template_by_level_and_with_values():
    assert yaml.safe_load(template("settings.barcode", level="subject")) == {}
    skeleton = yaml.safe_load(template("settings.barcode", level="setup"))
    assert set(skeleton) == {
        "bits",
        "bit_duration_s",
        "init_duration_s",
        "enabled",
        "tolerance",
    }
    loaded, _ = load_tree(TREE)
    run = overlay(loaded, request("setup-a", S1, "task_a")).run
    text = template(
        "settings.sound",
        values=run.model_dump(mode="json"),
        provenance=dict(run.provenance),
    )
    assert yaml.safe_load(text)["reward"]["frequency_hz"] == 10000
    assert f"/reward/frequency_hz: subject subjects/{S1}.yaml:8" in text
    rows = json.loads(template("settings.cameras", fmt="schema"))
    assert {r["pointer"] for r in rows} >= {"/settings/cameras/failure"}


def test_diff_runs_names_the_runs_and_leaves_an_edit_changes(tmp_path):
    from murineshiftwork.config import load_config
    from murineshiftwork.config.introspect import diff_runs

    root = _copy(tmp_path)
    setup = root / "setups" / "setup-c.yaml"
    setup.write_text(
        setup.read_text().replace("bit_duration_s: 0.1", "bit_duration_s: 0.2")
    )
    machine = root / "machines" / "machine-a.yaml"
    machine.write_text(machine.read_text().replace("port: COM1", "port: COM7"))
    requests = [
        request("setup-c", S2, PS),
        request("setup-a", S1, "task_a"),
        request("setup-b", S1, "task_a"),
        request("setup-a", S2, PS),
    ]
    diffs = {
        d.request.split(" task=")[0]: d
        for d in diff_runs(requests, load_config(TREE), load_config(root))
    }
    c = diffs[f"session setup=setup-c subject={S2}"]
    assert c.status == "changed"
    assert [(x.pointer, x.before, x.after) for x in c.changes] == [
        ("/settings/barcode/bit_duration_s", 0.1, 0.2)
    ]
    a = diffs[f"session setup=setup-a subject={S1}"]
    assert [x.pointer for x in a.changes] == ["/devices/bpod-a/port"]
    assert diffs[f"session setup=setup-a subject={S2}"].status == "refused"


def test_diff_runs_reports_a_run_an_edit_breaks(tmp_path):
    from murineshiftwork.config import load_config
    from murineshiftwork.config.introspect import diff_runs

    root = _copy(tmp_path)
    setup = root / "setups" / "setup-c.yaml"
    setup.write_text(setup.read_text().replace("cameras: cams-1", "cameras: cams-9"))
    [d] = diff_runs([request("setup-c", S2, PS)], load_config(TREE), load_config(root))
    assert d.status == "now-refused" and "cams-9" in d.error
