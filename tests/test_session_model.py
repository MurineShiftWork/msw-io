"""Session file models: round trips, strict JSON, declarations, and the v2 reader."""

from __future__ import annotations

import json
import math
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from murineshiftwork.components import REGISTRY, RegistryError, TrialTime, lookup
from murineshiftwork.config import ContentHashError, ResolvedMachine, ResolvedRun
from murineshiftwork.readers.session import read_session_data
from murineshiftwork.session_model import (
    BoundRecord,
    ConfigRef,
    Counts,
    RunRecord,
    RunRequest,
    Session,
    SessionIdentity,
    StateTarget,
    StateUpdate,
    Trial,
    TrialsHeader,
    header_line,
    loads_strict,
    read_state_text,
    read_trials_text,
    strict_json,
)

DATA = Path(__file__).parent / "data"
SESSION_UUID = "0b9a4f8e-5c61-4d3a-9e2f-1a7b3c5d7e90"
T0 = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)


def make_session(**update) -> Session:
    session = Session(
        identity=SessionIdentity(
            session_uuid=SESSION_UUID,
            basename="sub_m0000001_001__20261201_093000__sequence",
            subject="sub_m0000001_001",
            machine="machine-a",
            setup="setup-a",
            box="box-a",
            task="sequence",
            task_version=3,
            started_at=T0,
        ),
        config=ConfigRef(payload_sha256="a" * 64, run_id=SESSION_UUID),
        files={"run": "x.msw.run.json", "trials": "x.msw.trials.jsonl"},
        clocks={"bpod": {"origin_wall": T0}},
    )
    return session.model_copy(update=update) if update else session


def make_trial(row: int, **fields) -> Trial:
    base = {
        "session_uuid": SESSION_UUID,
        "row": row,
        "trial_index": row,
        "task_version": 3,
        "t": TrialTime(
            end_wall=T0 + timedelta(seconds=row),
            start_bpod=row * 1.0,
            end_bpod=row * 1.0 + 0.5,
        ),
    }
    return Trial(**(base | fields))


# ----------------------------------------------------------------------- session


def test_session_round_trips_through_yaml_at_start_and_end():
    start = make_session()
    assert Session.from_yaml(start.to_yaml()) == start

    end = Session.model_validate(
        start.to_data()
        | {
            "status": "complete",
            "ended_at": (T0 + timedelta(hours=1)).isoformat(),
            "counts": Counts(rows=12, trials=10).model_dump(),
        }
    )
    text = end.to_yaml()
    assert Session.from_yaml(text) == end
    data = loads_strict(json.dumps(end.to_data()))
    assert data["msw_format_version"] == 3
    assert data["model"] == "msw.session"


def test_session_checks_run_id_and_end_state():
    data = make_session().to_data()
    with pytest.raises(ValidationError, match="run_id"):
        Session.model_validate(
            data | {"config": data["config"] | {"run_id": str(uuid.uuid4())}}
        )
    with pytest.raises(ValidationError, match="ended_at"):
        Session.model_validate(data | {"status": "complete"})
    with pytest.raises(ValidationError, match="status"):
        Session.model_validate(data | {"status": "finished"})
    naive = data | {"identity": data["identity"] | {"started_at": "2026-12-01T09:30"}}
    with pytest.raises(ValidationError):
        Session.model_validate(naive)


def test_session_keeps_unknown_fields_and_reads_newer_minor():
    data = make_session().to_data() | {"schema_version": "3.7", "later_block": {"a": 1}}
    session = Session.from_data(data)
    assert session.to_data()["later_block"] == {"a": 1}


@pytest.mark.parametrize(
    ("model", "version"),
    [("msw.session", "4.0"), ("msw.session", "3"), ("msw.trials", "3.0")],
)
def test_session_refuses_other_declarations(model, version):
    data = make_session().to_data() | {"model": model, "schema_version": version}
    with pytest.raises((RegistryError, ValueError)):
        Session.from_data(data)


def test_v2_session_yaml_is_not_read_as_v3():
    v2 = next((DATA / "fixture_v2").glob("*.msw.session.yaml")).read_text()
    with pytest.raises(RegistryError):
        Session.from_yaml(v2)


# ------------------------------------------------------------------------ trials


def test_trial_rows_round_trip_with_header_and_cut_last_line():
    header = TrialsHeader(session_uuid=SESSION_UUID, task="sequence", task_version=3)
    rows = [
        make_trial(
            0,
            params={"iti_s": 0.5},
            outcome={"category": "correct"},
            reward=[
                {
                    "modality": "liquid",
                    "substance": "water",
                    "amount": 2.0,
                    "unit": "ul",
                    "port": 3,
                }
            ],
            events=[{"name": "poke", "t": 1.25, "data": {"port": 3}}],
        ),
        make_trial(1, kind=["barcode"], trial_index=None),
    ]
    text = header_line(header) + "\n" + "".join(r.to_line() + "\n" for r in rows)
    assert read_trials_text(text) == (header, rows)
    assert read_trials_text(text + '{"session_uuid": "cut') == (header, rows)


def test_trial_uuid_follows_session_and_row():
    row = make_trial(5)
    assert row.trial_uuid == str(uuid.uuid5(uuid.UUID(SESSION_UUID), "5"))
    with pytest.raises(ValidationError, match="trial_uuid"):
        make_trial(5, trial_uuid=str(uuid.uuid4()))


def test_trial_rows_must_be_in_order():
    header = TrialsHeader(session_uuid=SESSION_UUID, task="sequence", task_version=3)
    text = header_line(header) + "\n" + make_trial(1).to_line() + "\n"
    with pytest.raises(ValueError, match="expected row 0"):
        read_trials_text(text)


@pytest.mark.parametrize(
    "fields",
    [
        {"params": {"x": float("nan")}},
        {"outcome": {"x": math.inf}},
        {"params": {"pair": (1.0, 2.0)}},
        {"states": {1: "a"}},
        {"hw": {"bpod": {"States timestamps": {"A": [(0.1, 0.2)]}}}},
    ],
)
def test_trial_refuses_non_strict_json(fields):
    with pytest.raises(ValidationError):
        make_trial(0, **fields)


def test_strict_json_converts_a_bpod_export():
    export = {
        "Bpod start timestamp": np.float64(1.5),
        "States timestamps": {"WaitForPoke": [(0.0, 1.2)], "Reward": [(math.nan,) * 2]},
        "Events timestamps": {"Port3In": np.array([0.4, 1.1])},
    }
    row = make_trial(0, hw={"bpod": strict_json(export)})
    back = Trial.from_line(row.to_line())
    assert back.hw.bpod == {
        "Bpod start timestamp": 1.5,
        "States timestamps": {"WaitForPoke": [[0.0, 1.2]], "Reward": [[None, None]]},
        "Events timestamps": {"Port3In": [0.4, 1.1]},
    }


def test_loads_strict_refuses_nan_text():
    with pytest.raises(ValueError, match="NaN"):
        Trial.from_line(make_trial(0).to_line().replace('"params":{}', '"params":NaN'))


def test_unconverted_task_uses_info_not_slots():
    row = make_trial(0, info={"outcome": "correct", "steps": [1, 2]})
    assert Trial.from_line(row.to_line()).info == {
        "outcome": "correct",
        "steps": [1, 2],
    }
    with pytest.raises(ValidationError, match="either info"):
        make_trial(0, info={"outcome": "correct"}, params={"iti_s": 1.0})


def test_task_types_its_slot_by_subclassing():
    from pydantic import BaseModel

    class Params(BaseModel):
        iti_s: float

    class TypedTrial(Trial):
        params: Params  # type: ignore[assignment]

    row = TypedTrial.from_line(make_trial(0, params={"iti_s": 0.5}).to_line())
    assert row.params.iti_s == 0.5
    with pytest.raises(ValidationError):
        TypedTrial.from_line(make_trial(0, params={"iti": 0.5}).to_line())


# ------------------------------------------------------------------------- state


def make_update(seq: int, **fields) -> StateUpdate:
    base = {
        "run_id": SESSION_UUID,
        "seq": seq,
        "at": T0,
        "target": StateTarget(kind="subject", name="sub_m0000001_001"),
        "path": "/state/tasks/sequence/curriculum/levels/A",
        "value": {"level": 12},
        "basis": "b" * 64,
    }
    return StateUpdate(**(base | fields))


def test_state_updates_round_trip_and_declare_themselves():
    updates = [make_update(0), make_update(1, op="merge", value={"x": [1, 2]})]
    text = "".join(u.to_line() + "\n" for u in updates)
    assert read_state_text(text) == updates
    assert read_state_text(text + '{"model":') == updates
    line = json.loads(updates[0].to_line())
    assert (line["model"], line["schema_version"]) == ("msw.state_updates", "1.0")


def test_state_update_id_is_stable_and_order_checked():
    assert make_update(3).update_uuid == make_update(3).update_uuid
    assert make_update(3).update_uuid != make_update(4).update_uuid
    with pytest.raises(ValueError, match="expected seq 0"):
        read_state_text(make_update(1).to_line() + "\n")


@pytest.mark.parametrize(
    "fields",
    [
        {"path": "state.level"},
        {"path": "/"},
        {"op": "delete"},
        {"at": datetime(2026, 1, 1)},
    ],
)
def test_state_update_refuses_bad_fields(fields):
    with pytest.raises(ValidationError):
        make_update(0, **fields)


# ------------------------------------------------------------------- run records


@pytest.fixture
def resolved() -> ResolvedRun:
    run = ResolvedRun(
        machine=ResolvedMachine(name="machine-a"),
        setup={"name": "setup-a"},
        subject={"name": "sub_m0000001_001"},
        task={"name": "sequence"},
        settings={"tasks": {"sequence": {"iti_s": 0.5}}},
        run_id=SESSION_UUID,
    )
    return run.with_hash()


def test_run_record_round_trips_and_checks_the_payload_hash(resolved):
    request = RunRequest.session(
        "setup-a",
        "sub_m0000001_001",
        "sequence",
        run_id=SESSION_UUID,
        sets=["tasks.sequence.n_trials=5"],
    )
    record = RunRecord(request=request, resolved=resolved)
    back = RunRecord.from_json(record.to_json())
    assert back == record
    assert back.payload_sha256 == resolved.compute_hash()

    tampered = json.loads(record.to_json())
    tampered["resolved"]["task"] = {"name": "other"}
    with pytest.raises(ContentHashError):
        RunRecord.from_json(json.dumps(tampered))


def test_run_record_carries_the_essential_overrides(resolved):
    from murineshiftwork.config import Override, ValueOrigin

    request = RunRequest.session(
        "setup-a", "sub_m0000001_001", "sequence", run_id=SESSION_UUID
    )
    override = Override(
        pointer="/settings/barcode/bits",
        value=30,
        origin=ValueOrigin(
            kind="config", level="subject", origin="a.yaml", file="a.yaml"
        ),
        replaced=(
            ValueOrigin(
                kind="config", level="setup", origin="b.yaml", file="b.yaml", value=20
            ),
        ),
    )
    record = RunRecord(request=request, resolved=resolved, overrides=[override])
    back = RunRecord.from_json(record.to_json())
    assert back.overrides == [override]
    assert json.loads(record.to_json())["schema_version"] == "1.2"


def test_run_record_names_the_state_write_target_and_basis(resolved):
    request = RunRequest.session(
        "setup-a",
        "sub_m0000001_001",
        "sequence",
        run_id=SESSION_UUID,
        state_basis="a" * 64,
    )
    record = RunRecord(request=request, resolved=resolved, state_write="return")
    back = RunRecord.from_json(record.to_json())
    assert (back.state_write, back.request.state_basis) == ("return", "a" * 64)
    with pytest.raises(ValidationError, match="state_write"):
        RunRecord(request=request, resolved=resolved, state_write="disk")


def test_run_record_refuses_another_run(resolved):
    request = RunRequest.check_run("setup-a", run_id=str(uuid.uuid4()))
    with pytest.raises(ValidationError, match="run_id"):
        RunRecord(request=request, resolved=resolved)


def test_bound_record_round_trips_with_a_stable_hash():
    bound = BoundRecord(
        run_id=SESSION_UUID,
        payload_sha256="a" * 64,
        bound_at=T0,
        packages={"msw-io": "2.0.0"},
        device_nodes={"bpod-a": "COM3"},
        services={"camera_agents.agent-a": "http://agent-a.example.invalid/api/v1"},
        endpoints={"services.camera_agents.agent-a.url": "host file"},
        secrets={"service_token": "file"},
        valves={
            "1": {"calibration": "/boxes/box-a/valves/1/calibration", "open_s": 0.05}
        },
    )
    back = BoundRecord.from_json(bound.to_json())
    assert back == bound
    assert back.sha256() == bound.sha256()


# --------------------------------------------------------- v2 era is unaffected


@pytest.mark.parametrize("fixture", ["fixture_v2", "fixture_sequence"])
def test_v2_session_reader_still_reads_v2_sessions(fixture):
    data = read_session_data(session_dir=DATA / fixture)
    assert data["artifact_format"] == "session_yaml"
    assert data["is_complete_session"] is True
    assert data["settings.process"]["subject"] == "_test_subject"
    assert data["df"] is not None and len(data["df"]) > 0


def test_file_models_are_registered():
    for name, version, cls in [
        ("msw.session", "3.2", Session),
        ("msw.trials", "2.0", TrialsHeader),
        ("msw.state_updates", "1.0", StateUpdate),
        ("msw.run", "1.2", RunRecord),
        ("msw.bound_run", "1.1", BoundRecord),
    ]:
        assert lookup(name, version) is cls
    loaded = REGISTRY.load(make_session().to_data())
    assert loaded == make_session()


def test_session_end_version_carries_state_apply():
    from murineshiftwork.session_model import StateApply, StateConflict, StateTarget

    conflict = StateConflict(
        update_uuid=str(uuid.uuid4()),
        target=StateTarget(kind="subject", name="sub_m0000001_001"),
        path="/state/tasks/sequence/curriculum/levels/A",
        kept_run=SESSION_UUID,
        dropped_run=str(uuid.uuid4()),
        dropped_value={"level": 11},
    )
    applied = StateApply(applied=[str(uuid.uuid4())], conflicts=[conflict])
    session = make_session(state_apply=applied)
    assert Session.from_yaml(session.to_yaml()).state_apply == applied
