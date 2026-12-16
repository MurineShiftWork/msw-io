"""Several session manifest files in one container read as one."""

from __future__ import annotations

import yaml

from murineshiftwork.namespace.manifest import (
    append_acquisition_to_session,
    end_observation_in_session,
    finalize_acquisition_in_session,
    init_session_manifest,
    observe_acquisition_in_session,
)
from murineshiftwork.namespace.manifest_merge import (
    is_session_manifest_name,
    read_session_manifest,
    session_manifest_files,
)
from murineshiftwork.readers.container import validate_session_container
from murineshiftwork.readers.validate_cli import check_session

S = "m1__20261214_101500__ephys"
PXI = "m1__20261214_101500__pxi"
PHOTO = "m1__20261214_101500__photo"
TASK = "m1__20261214_101510__msw__periodic_trigger_with_video"
VIDEO = "m1__20261214_101510__video_flir__v1"


def _write(path, acquisitions, **top):
    data = {"msw_manifest_version": 1, "session_name": S, **top}
    data["acquisitions"] = acquisitions
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def _entry(basename, status="complete", **extra):
    ended = None if status == "running" else "2026-12-14T11:00:00+00:00"
    return {
        "basename": basename,
        "started_at": "2026-12-14T10:15:00+00:00",
        "ended_at": ended,
        "status": status,
        **extra,
    }


def _by_name(merged):
    return {a["basename"]: a for a in merged.acquisitions}


def test_names():
    for name in (
        "session_manifest.yaml",
        "session_manifest.3f9a1c07.yaml",
        "session_manifest (2).yaml",
    ):
        assert is_session_manifest_name(name)
    for name in (
        "session_manifest.yaml.tmp",
        "acquisition_manifest.yaml",
        "old_session_manifest.yaml",
    ):
        assert not is_session_manifest_name(name)


def test_single_file_reads_as_itself(tmp_path):
    init_session_manifest(tmp_path, S)
    append_acquisition_to_session(tmp_path, TASK)
    merged = read_session_manifest(tmp_path)
    on_disk = yaml.safe_load((tmp_path / "session_manifest.yaml").read_text())
    assert merged.data == on_disk
    assert not merged.is_split
    assert merged.conflicts == merged.notes == []


def test_no_manifest(tmp_path):
    assert read_session_manifest(tmp_path) is None
    assert session_manifest_files(tmp_path / "missing") == []


def test_copies_from_two_rigs_are_a_union(tmp_path):
    """The folder from the issue: photometry rig and behaviour rig copies."""
    _write(tmp_path / "session_manifest.yaml", [_entry(PHOTO)])
    _write(
        tmp_path / "session_manifest (2).yaml",
        [
            _entry(PXI, "running", location="remote", backend="openephys"),
            _entry(TASK),
            _entry(VIDEO),
        ],
    )
    merged = read_session_manifest(tmp_path)

    assert [p.name for p in merged.sources] == [
        "session_manifest.yaml",
        "session_manifest (2).yaml",
    ]
    assert list(_by_name(merged)) == [PHOTO, PXI, TASK, VIDEO]
    assert merged.provenance[PHOTO]["owner"] == "session_manifest.yaml"
    assert merged.provenance[TASK]["owner"] == "session_manifest (2).yaml"
    assert merged.conflicts == []


def test_observer_entry_joins_the_owner(tmp_path):
    """oe-remote owns the recording; the joining run observed it."""
    host = tmp_path / "host"
    rig = tmp_path / "rig"
    for d in (host, rig):
        d.mkdir()
        init_session_manifest(d, S)
    append_acquisition_to_session(
        host, PXI, extra={"location": "remote", "backend": "openephys"}
    )
    finalize_acquisition_in_session(host, PXI, status="complete")
    append_acquisition_to_session(rig, TASK)
    observe_acquisition_in_session(rig, PXI, observer=TASK, host="rig")
    end_observation_in_session(rig, PXI, observer=TASK, observed_status="recording")

    (tmp_path / "session_manifest.yaml").write_text(
        (rig / "session_manifest.yaml").read_text()
    )
    (tmp_path / "session_manifest.ab12cd34.yaml").write_text(
        (host / "session_manifest.yaml").read_text()
    )
    merged = read_session_manifest(tmp_path)
    pxi = _by_name(merged)[PXI]

    assert pxi["status"] == "complete"
    assert pxi["location"] == "remote"
    assert "role" not in pxi
    [obs] = pxi["observations"]
    assert (obs["by"], obs["status"]) == (TASK, "recording")
    assert merged.provenance[PXI] == {
        "owner": "session_manifest.ab12cd34.yaml",
        "observers": ["session_manifest.yaml"],
    }


def test_observed_only_is_unknown(tmp_path):
    init_session_manifest(tmp_path, S)
    observe_acquisition_in_session(
        tmp_path, PXI, observer=TASK, extra={"location": "remote"}
    )
    pxi = _by_name(read_session_manifest(tmp_path))[PXI]
    assert pxi["status"] == "unknown"
    assert pxi["observed_only"] is True


def test_ended_entry_supersedes_running_copy(tmp_path):
    _write(tmp_path / "session_manifest.yaml", [_entry(TASK, "running")])
    _write(tmp_path / "session_manifest (2).yaml", [_entry(TASK, "complete")])
    merged = read_session_manifest(tmp_path)
    assert _by_name(merged)[TASK]["status"] == "complete"
    assert merged.conflicts == []
    assert "superseded" in merged.notes[0]


def test_two_ended_owners_that_differ_are_a_conflict(tmp_path):
    _write(tmp_path / "session_manifest.yaml", [_entry(TASK, "complete")])
    _write(tmp_path / "session_manifest.x.yaml", [_entry(TASK, "aborted")])
    merged = read_session_manifest(tmp_path)
    assert _by_name(merged)[TASK]["status"] == "complete"
    [conflict] = merged.conflicts
    assert "session_manifest.x.yaml" in conflict
    assert "status" in conflict


def test_top_level(tmp_path):
    _write(
        tmp_path / "session_manifest.yaml",
        [],
        msw_namespace_version="4.3",
        metadata={"a": 1},
    )
    _write(
        tmp_path / "session_manifest.b.yaml",
        [],
        msw_namespace_version="4.2",
        metadata={"a": 2},
    )
    merged = read_session_manifest(tmp_path)
    assert merged.data["msw_namespace_version"] == "4.3"
    assert any("msw_namespace_version" in n for n in merged.notes)
    assert any(c.startswith("metadata") for c in merged.conflicts)


def test_unreadable_file_is_reported(tmp_path):
    _write(tmp_path / "session_manifest.yaml", [_entry(TASK)])
    (tmp_path / "session_manifest.bad.yaml").write_text("- a list\n")
    merged = read_session_manifest(tmp_path)
    assert [a["basename"] for a in merged.acquisitions] == [TASK]
    assert merged.unreadable[0].startswith("session_manifest.bad.yaml")


def test_container_report_uses_every_manifest(tmp_path):
    for bn in (PHOTO, TASK, VIDEO):
        (tmp_path / bn).mkdir()
    _write(tmp_path / "session_manifest.yaml", [_entry(PHOTO)])
    _write(
        tmp_path / "session_manifest (2).yaml",
        [_entry(PXI, location="remote"), _entry(TASK), _entry(VIDEO)],
    )
    report = validate_session_container(tmp_path)
    assert report.is_consistent
    assert report.remote == [PXI]
    assert report.manifest_files == [
        "session_manifest.yaml",
        "session_manifest (2).yaml",
    ]


def test_validate_reports_the_merge(tmp_path):
    (tmp_path / TASK).mkdir()
    _write(tmp_path / "session_manifest.a.yaml", [_entry(TASK, "complete")])
    _write(tmp_path / "session_manifest.b.yaml", [_entry(TASK, "aborted")])
    check = check_session("container", tmp_path)
    assert any(i.startswith("manifest: ") for i in check.issues)
    assert check.notes[0].startswith("merged session_manifest.a.yaml")


def test_observed_only_local_entry_is_an_issue(tmp_path):
    init_session_manifest(tmp_path, S)
    observe_acquisition_in_session(tmp_path, VIDEO, observer=TASK)
    report = validate_session_container(tmp_path)
    assert any("observed only" in m for m in report.status_issues)
