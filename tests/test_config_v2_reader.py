"""Reading a v2 config tree as v3 fragments with a migration map and alias table."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from config_v3_support import resolution_of

from murineshiftwork.config import ConfigError
from murineshiftwork.config.v2 import CONVERSIONS, AliasTable, read_v2_tree

DATA = Path(__file__).parent / "data"
V2 = DATA / "config_v2"
MAP = yaml.safe_load((DATA / "config_v2_migrate" / "map.yaml").read_text())
ALIASES = yaml.safe_load((DATA / "config_v2_migrate" / "aliases.yaml").read_text())
SUBJECT = "prj001_m0001"


@pytest.fixture(scope="module")
def reading():
    return read_v2_tree(V2, MAP, ALIASES, timezone="Europe/Berlin")


def test_fragments_are_labelled_by_source(reading):
    labels = [label for label, _ in reading.fragments]
    assert "v2:setups/setup-a.yaml" in labels
    assert "map:machines.machine-a" in labels
    assert f"v2:subjects/{SUBJECT}.yaml" in labels
    assert not any("setup-x" in label or "machine-x" in label for label in labels)
    assert not any("_flush" in label for label in labels)


def test_the_merged_document_validates(reading):
    doc = reading.load().document
    box = doc.machines["machine-a"].boxes["box-a"]
    cal = box.valves[1].calibration
    assert cal.measured_at.utcoffset().total_seconds() == 7200
    assert cal.provenance.source == "migrated"
    assert cal.substance == "water"
    assert doc.setups["setup-a"].settings["cameras"] == {"failure": "continue"}
    assert doc.procedures["flush"].presets["wash"]["cycles"] == 120
    # v2 subject files carry no lab id; it is the key's first token
    for key, subject in doc.subjects.items():
        expected = None if key.startswith("_") else key.split("_")[0]
        assert subject.identity.subject_id == expected


def test_aliases_convert_units_and_shapes(reading):
    doc = reading.load().document
    subject = doc.subjects[SUBJECT].settings
    assert subject["tasks"]["task_a"]["trial"]["rewards"] == {
        "unit": "ul",
        "amounts": [0, 0, 0, 2.5],
    }
    assert subject["tasks"]["task_a"]["stop"]["duration"]["value_s"] == 3600
    assert subject["sound"]["reward"] == {"kind": "noise", "amplitude": 0.1}
    task_b = doc.tasks["task_b"]
    assert task_b.settings["tasks"]["task_b"]["probabilities"] == [
        [0.1, 0.9],
        [0.9, 0.1],
    ]
    assert task_b.requires == ["bpod", "box"]


def test_nothing_is_dropped_silently(reading):
    where = {issue.where for issue in reading.issues}
    assert f"subjects/{SUBJECT}.yaml: unknown_key" in where
    assert "map:machines.machine-a.boxes.box-a.ports.3" in where
    assert "map:machines.machine-a.boxes.box-a.calibration_note" in where
    assert "setups/setup-a.yaml: hooks" in where
    assert "setups/setup-a.yaml: task_overrides.task_b" in where
    assert reading.dropped == {
        "tasks/task_b/task.yaml: ttl_identifier_sequence": "no code reads it"
    }


def test_a_v2_tree_resolves_with_provenance_naming_v2_files(reading):
    run, prov = resolution_of(
        reading.load(), "setup-a", SUBJECT, "task_a", package_defaults={}
    )
    rewards = "/settings/tasks/task_a/trial/rewards/amounts"
    amounts = run.settings["tasks"]["task_a"]["trial"]["rewards"]["amounts"]
    assert list(amounts) == [0, 0, 0, 2.5]
    assert prov[rewards].origin.origin == f"v2:subjects/{SUBJECT}.yaml"
    assert prov["/settings/barcode/bit_duration_s"].origin.origin.startswith(
        ("v2:", "map:")
    )


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("ms_to_s", [250.0, 2]),
        ("min_to_s", 60),
        ("percent_to_fraction", [[25, 75]]),
        ("amount_ul", 2.5),
        ("amounts_ul", [0, 2.5]),
        ("distribution_ul", {1: [{"amount_ul": 2, "p": 0.5}]}),
        ("items_amount_ul", [{"amount_ul": 2, "p": 1}]),
        ("sound_kind", -1),
        ("sound_kind", 5000),
    ],
)
def test_conversions_have_inverses(name, value):
    forward, backward = CONVERSIONS[name]
    back = backward(forward(value))
    if name == "distribution_ul":
        value = {str(k): v for k, v in value.items()}
    assert back == value


@pytest.mark.parametrize(
    "entry",
    [
        {"status": "kept"},
        {"status": "renamed"},
        {"status": "renamed", "to": "settings.x", "convert": "furlongs"},
    ],
)
def test_malformed_alias_entries_are_refused(entry):
    with pytest.raises(ConfigError):
        AliasTable({"common": {"k": entry}})


def test_a_map_reference_to_a_missing_block_is_refused():
    box = {
        "copy_valves": "setups/setup-a.yaml calibrations.nope",
        "ports": {1: {"reward": {"modality": "liquid", "substance": "water"}}},
    }
    broken = {**MAP, "machines": {"machine-a": {"boxes": {"box-a": box}}}}
    with pytest.raises(ConfigError, match="missing"):
        read_v2_tree(V2, broken, ALIASES, timezone="UTC")
