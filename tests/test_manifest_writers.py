"""Manifest writer lifecycle + round-trip through the container reader.

Covers the write side of the IO contract: session/acquisition manifest creation,
acquisition + subprotocol append/finalize, and that what the writers produce is
read back consistently by enumerate_acquisitions / validate_session_container.
"""

from __future__ import annotations

import pytest
import yaml

from murineshiftwork.namespace.manifest import (
    append_acquisition_to_session,
    append_subprotocol,
    end_observation_in_session,
    finalize_acquisition_in_session,
    finalize_subprotocol,
    init_acquisition_manifest,
    init_session_manifest,
    observe_acquisition_in_session,
)
from murineshiftwork.readers import enumerate_acquisitions, validate_session_container

_BEHAV = "s1__20260620_120000_000000__sequence__v1"


def _read(p):
    return yaml.safe_load(p.read_text()) or {}


# --- session manifest ---


def test_init_session_manifest_creates_stamped_file(tmp_path):
    init_session_manifest(tmp_path, "host_session_x")
    data = _read(tmp_path / "session_manifest.yaml")
    assert data["type"] == "session"
    assert data["session_name"] == "host_session_x"
    assert data["acquisitions"] == []
    assert data["msw_manifest_version"] == 1
    assert data["msw_namespace_version"]  # stamped with the spec version


def test_init_session_manifest_is_idempotent(tmp_path):
    init_session_manifest(tmp_path, "first")
    init_session_manifest(tmp_path, "second")  # must not overwrite
    assert _read(tmp_path / "session_manifest.yaml")["session_name"] == "first"


def test_append_acquisition_then_finalize(tmp_path):
    init_session_manifest(tmp_path, "host")
    append_acquisition_to_session(tmp_path, _BEHAV, started_at="2026-06-20T12:00:00")
    entry = _read(tmp_path / "session_manifest.yaml")["acquisitions"][0]
    assert entry["basename"] == _BEHAV
    assert entry["status"] == "running"
    assert entry["started_at"] == "2026-06-20T12:00:00"
    assert entry["ended_at"] is None

    finalize_acquisition_in_session(tmp_path, _BEHAV, status="complete")
    entry = _read(tmp_path / "session_manifest.yaml")["acquisitions"][0]
    assert entry["status"] == "complete"
    assert entry["ended_at"] is not None


def test_append_acquisition_is_deduplicated(tmp_path):
    append_acquisition_to_session(tmp_path, _BEHAV)
    append_acquisition_to_session(tmp_path, _BEHAV)  # same basename, no dup
    acqs = _read(tmp_path / "session_manifest.yaml")["acquisitions"]
    assert [a["basename"] for a in acqs] == [_BEHAV]


def test_append_acquisition_creates_manifest_when_absent(tmp_path):
    # no init first: append must create a usable session manifest
    append_acquisition_to_session(tmp_path, _BEHAV)
    assert (tmp_path / "session_manifest.yaml").exists()
    assert _read(tmp_path / "session_manifest.yaml")["acquisitions"][0]["basename"] == (
        _BEHAV
    )


def test_finalize_missing_acquisition_is_noop(tmp_path):
    init_session_manifest(tmp_path, "host")
    finalize_acquisition_in_session(tmp_path, "nonexistent__acq")  # must not raise
    assert _read(tmp_path / "session_manifest.yaml")["acquisitions"] == []


# --- acquisition manifest + subprotocols ---


def test_init_acquisition_manifest_with_metadata(tmp_path):
    acq = tmp_path / _BEHAV
    acq.mkdir()
    init_acquisition_manifest(
        acq, _BEHAV, metadata={"source": "legacy_matlab", "legacy_subject": "old01"}
    )
    data = _read(acq / "acquisition_manifest.yaml")
    assert data["type"] == "acquisition"
    assert data["acquisition_name"] == _BEHAV
    assert data["subprotocols"] == []
    assert data["metadata"]["source"] == "legacy_matlab"


def test_subprotocol_append_then_finalize(tmp_path):
    acq = tmp_path / _BEHAV
    acq.mkdir()
    init_acquisition_manifest(acq, _BEHAV)
    append_subprotocol(acq, "power_ramp", "ramp.msw.df.jsonl", barcode_start=10)
    sp = _read(acq / "acquisition_manifest.yaml")["subprotocols"][0]
    assert sp["name"] == "power_ramp"
    assert sp["file"] == "ramp.msw.df.jsonl"
    assert sp["barcode_start"] == 10
    assert sp["status"] == "running"

    finalize_subprotocol(acq, "power_ramp", barcode_end=42, status="complete")
    sp = _read(acq / "acquisition_manifest.yaml")["subprotocols"][0]
    assert sp["barcode_end"] == 42
    assert sp["status"] == "complete"


# --- write -> read round-trip ---


def test_written_manifest_reconciles_with_reader(tmp_path):
    # build a container the way TaskProcess does, then read it back
    (tmp_path / _BEHAV).mkdir()
    init_session_manifest(tmp_path, "host")
    append_acquisition_to_session(tmp_path, _BEHAV)
    finalize_acquisition_in_session(tmp_path, _BEHAV)

    infos = {i.basename: i for i in enumerate_acquisitions(tmp_path)}
    assert _BEHAV in infos
    assert infos[_BEHAV].in_manifest is True
    assert infos[_BEHAV].on_disk is True
    assert infos[_BEHAV].status == "complete"

    report = validate_session_container(tmp_path)
    assert report.is_consistent is True


# --- extra keys on a session entry ---


def test_append_acquisition_extra_round_trips(tmp_path):
    (tmp_path / _BEHAV).mkdir()
    init_session_manifest(tmp_path, "host")
    append_acquisition_to_session(tmp_path, _BEHAV, extra={"cameras": ["top"]})
    finalize_acquisition_in_session(tmp_path, _BEHAV)

    entry = _read(tmp_path / "session_manifest.yaml")["acquisitions"][0]
    assert entry["cameras"] == ["top"]
    assert entry["status"] == "complete"  # finalize keeps the extra key
    # readers ignore the unknown key
    infos = {i.basename: i for i in enumerate_acquisitions(tmp_path)}
    assert infos[_BEHAV].status == "complete"
    assert validate_session_container(tmp_path).is_consistent is True


def test_append_acquisition_extra_cannot_replace_standard_keys(tmp_path):
    with pytest.raises(ValueError, match="status"):
        append_acquisition_to_session(tmp_path, _BEHAV, extra={"status": "complete"})
    assert not (tmp_path / "session_manifest.yaml").exists()


def test_append_acquisition_extra_merges_into_existing_entry(tmp_path):
    init_session_manifest(tmp_path, "host")
    append_acquisition_to_session(tmp_path, _BEHAV, started_at="t0")
    append_acquisition_to_session(
        tmp_path, _BEHAV, started_at="t1", extra={"cameras": ["top"]}
    )

    acqs = _read(tmp_path / "session_manifest.yaml")["acquisitions"]
    assert len(acqs) == 1
    assert acqs[0]["cameras"] == ["top"]
    assert acqs[0]["started_at"] == "t0"  # standard keys of the entry are kept


def test_append_acquisition_extra_tuple_stays_safe_loadable(tmp_path):
    """A tuple in extra is written as a plain list, not ``!!python/tuple``."""
    init_session_manifest(tmp_path, "host")
    append_acquisition_to_session(tmp_path, _BEHAV, extra={"cameras": ("top", "side")})

    text = (tmp_path / "session_manifest.yaml").read_text()
    assert "!!python" not in text
    entry = yaml.safe_load(text)["acquisitions"][0]
    assert entry["cameras"] == ["top", "side"]
    # later writers still read the manifest back
    finalize_acquisition_in_session(tmp_path, _BEHAV)
    assert _read(tmp_path / "session_manifest.yaml")["acquisitions"][0]["status"] == (
        "complete"
    )


def test_unrepresentable_value_keeps_existing_manifest(tmp_path):
    init_session_manifest(tmp_path, "host")
    before = (tmp_path / "session_manifest.yaml").read_text()
    with pytest.raises(yaml.representer.RepresenterError):
        append_acquisition_to_session(tmp_path, _BEHAV, extra={"cameras": object()})
    assert (tmp_path / "session_manifest.yaml").read_text() == before
    assert not (tmp_path / "session_manifest.yaml.tmp").exists()


# --- observer entries ---

_PEER = "s1__20260620_115900_000000__ephys"
_PEER_KEYS = {"backend": "openephys", "location": "remote", "host": "oe-host:37497"}


def test_observer_entry_has_no_owner_lifecycle(tmp_path):
    (tmp_path / _BEHAV).mkdir()
    init_session_manifest(tmp_path, "host")
    append_acquisition_to_session(tmp_path, _BEHAV)
    observe_acquisition_in_session(
        tmp_path, _PEER, observer=_BEHAV, host="rig-1", extra=_PEER_KEYS
    )

    entry = _read(tmp_path / "session_manifest.yaml")["acquisitions"][1]
    assert entry["basename"] == _PEER
    assert entry["role"] == "observer"
    assert entry["status"] is None
    assert entry["started_at"] is None
    assert entry["backend"] == "openephys"
    [obs] = entry["observations"]
    assert obs["by"] == _BEHAV
    assert obs["host"] == "rig-1"
    assert obs["from"]
    assert obs["until"] is None

    # the reader lists it as remote, with no status issue
    report = validate_session_container(tmp_path, running_is_issue=True)
    assert report.remote == [_PEER]
    assert report.status_issues == [f"{_BEHAV}: status 'running'"]


def test_end_observation_sets_until_and_status(tmp_path):
    observe_acquisition_in_session(tmp_path, _PEER, observer=_BEHAV)
    end_observation_in_session(
        tmp_path, _PEER, observer=_BEHAV, observed_status="recording"
    )

    [obs] = _read(tmp_path / "session_manifest.yaml")["acquisitions"][0]["observations"]
    assert obs["status"] == "recording"
    assert obs["until"]


def test_observation_keeps_owner_entry(tmp_path):
    init_session_manifest(tmp_path, "host")
    append_acquisition_to_session(
        tmp_path, _PEER, extra={**_PEER_KEYS, "path": "/data/owner"}
    )
    observe_acquisition_in_session(
        tmp_path, _PEER, observer=_BEHAV, extra={**_PEER_KEYS, "path": "/x"}
    )

    [entry] = _read(tmp_path / "session_manifest.yaml")["acquisitions"]
    assert entry["status"] == "running"  # the owner's
    assert entry["path"] == "/data/owner"
    assert "role" not in entry
    assert len(entry["observations"]) == 1


def test_several_observers_each_close_their_own(tmp_path):
    other = "s1__20260620_121000_000000__sequence__v1"
    observe_acquisition_in_session(tmp_path, _PEER, observer=_BEHAV)
    end_observation_in_session(
        tmp_path, _PEER, observer=_BEHAV, observed_status="recording"
    )
    observe_acquisition_in_session(tmp_path, _PEER, observer=other)
    end_observation_in_session(
        tmp_path, _PEER, observer=other, observed_status="stopped"
    )

    obs = _read(tmp_path / "session_manifest.yaml")["acquisitions"][0]["observations"]
    assert [(o["by"], o["status"]) for o in obs] == [
        (_BEHAV, "recording"),
        (other, "stopped"),
    ]


def test_end_observation_without_open_observation_is_noop(tmp_path):
    end_observation_in_session(
        tmp_path, _PEER, observer=_BEHAV, observed_status="stopped"
    )
    assert not (tmp_path / "session_manifest.yaml").exists()
    observe_acquisition_in_session(tmp_path, _PEER, observer=_BEHAV)
    end_observation_in_session(
        tmp_path, _PEER, observer="nobody", observed_status="stopped"
    )
    [obs] = _read(tmp_path / "session_manifest.yaml")["acquisitions"][0]["observations"]
    assert obs["until"] is None


def test_observer_rejects_bad_keys_and_status(tmp_path):
    with pytest.raises(ValueError, match="status"):
        observe_acquisition_in_session(
            tmp_path, _PEER, observer=_BEHAV, extra={"status": "complete"}
        )
    with pytest.raises(ValueError, match="role"):
        observe_acquisition_in_session(
            tmp_path, _PEER, observer=_BEHAV, extra={"role": "owner"}
        )
    observe_acquisition_in_session(tmp_path, _PEER, observer=_BEHAV)
    with pytest.raises(ValueError, match="observed_status"):
        end_observation_in_session(
            tmp_path, _PEER, observer=_BEHAV, observed_status="RECORD"
        )
