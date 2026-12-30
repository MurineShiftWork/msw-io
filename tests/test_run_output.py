"""Run result, state update apply with conflicts, and the files connector."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import yaml
from config_v3_support import (
    PACKAGE_DEFAULTS,
    PACKAGES,
    RUN_ID,
    S1,
    TASK_VERSIONS,
    TREE,
    request,
)
from pydantic import ValidationError

from murineshiftwork.config import state_revision
from murineshiftwork.config.layered import load_layered
from murineshiftwork.config.layered_convert import convert_tree
from murineshiftwork.config.layered_resolve import resolve_layered
from murineshiftwork.output import (
    FilesConnector,
    OutputConnector,
    apply_subject_state,
)
from murineshiftwork.session_model import (
    STATE_CONFLICT,
    BoundRecord,
    Precheck,
    Prechecks,
    RunRecord,
    RunResult,
    StateApply,
    StateUpdate,
    read_state_text,
)
from murineshiftwork.session_model.state import StateTarget

T0 = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
OTHER_RUN = "00000000-0000-4000-8000-0000000000aa"
LEVELS = "/state/tasks/task_a/curriculum/levels"


def update(seq: int, path: str, value, *, basis, before=None, op="set", run=RUN_ID):
    return StateUpdate(
        run_id=run,
        seq=seq,
        at=T0 + timedelta(minutes=seq),
        target=StateTarget(kind="subject", name=S1),
        path=path,
        op=op,
        value=value,
        basis=basis,
        before=before,
    )


def base_state(level: int = 4, marker: dict | None = None) -> dict:
    state: dict = {"tasks": {"task_a": {"curriculum": {"levels": {"A": level}}}}}
    if marker:
        state["updated"] = marker
    return state


# --- RunResult -------------------------------------------------------------------------


def test_run_result_derives_ok_and_round_trips():
    result = RunResult(run_id=RUN_ID, kind="session", status="stopped")
    assert result.ok
    assert not RunResult(run_id=RUN_ID, kind="check", status="failed", exit_code=1).ok
    assert RunResult.from_json(result.to_json()) == result


@pytest.mark.parametrize(
    ("fields", "match"),
    [
        ({"status": "running"}, "not 'running'"),
        ({"status": "aborted", "ok": True}, "does not match"),
    ],
)
def test_run_result_refuses(fields, match):
    with pytest.raises(ValidationError, match=match):
        RunResult(run_id=RUN_ID, kind="session", **fields)


def test_run_result_refuses_updates_of_another_run():
    other = update(0, f"{LEVELS}/A", 5, basis="x", run=OTHER_RUN)
    with pytest.raises(ValidationError, match="belongs to run"):
        RunResult(
            run_id=RUN_ID, kind="session", status="complete", state_updates=[other]
        )


# --- apply ------------------------------------------------------------------------------


def test_same_revision_applies_and_marks_the_run():
    state = base_state()
    rev = state_revision(state)
    done = apply_subject_state(
        state,
        [
            update(0, f"{LEVELS}/A", 5, basis=rev),
            update(1, f"{LEVELS}/B", 1, basis=rev),
        ],
        subject=S1,
        run_id=RUN_ID,
        started_at=T0,
    )
    assert done.state["tasks"]["task_a"]["curriculum"]["levels"] == {"A": 5, "B": 1}
    assert len(done.result.applied) == 2 and not done.result.conflicts
    assert done.state["updated"] == {
        "run_id": RUN_ID,
        "started_at": T0.isoformat(),
        "revision": state_revision(done.state),
    }
    assert state["tasks"]["task_a"]["curriculum"]["levels"] == {"A": 4}


def test_stale_basis_on_an_untouched_path_applies_without_conflict():
    state = base_state()
    done = apply_subject_state(
        state,
        [update(0, f"{LEVELS}/A", 5, basis="old", before=4)],
        subject=S1,
        run_id=RUN_ID,
        started_at=T0,
    )
    assert done.result.applied and not done.result.conflicts


def test_later_run_wins_a_conflict_and_it_is_recorded():
    marker = {
        "run_id": OTHER_RUN,
        "started_at": (T0 - timedelta(hours=1)).isoformat(),
        "revision": "r",
    }
    state = base_state(level=9, marker=marker)
    updates = [
        update(0, f"{LEVELS}/A", 5, basis="old", before=4),
        update(1, f"{LEVELS}/A", 6, basis="old", before=4),
    ]
    done = apply_subject_state(state, updates, subject=S1, run_id=RUN_ID, started_at=T0)
    assert done.state["tasks"]["task_a"]["curriculum"]["levels"]["A"] == 6
    assert len(done.result.applied) == 2
    [conflict] = done.result.conflicts
    assert (conflict.kept_run, conflict.dropped_run, conflict.dropped_value) == (
        RUN_ID,
        OTHER_RUN,
        9,
    )


def test_earlier_run_loses_a_conflict_and_is_not_applied():
    marker = {
        "run_id": OTHER_RUN,
        "started_at": (T0 + timedelta(hours=1)).isoformat(),
        "revision": "r",
    }
    state = base_state(level=9, marker=marker)
    done = apply_subject_state(
        state,
        [update(0, f"{LEVELS}/A", 5, basis="old", before=4)],
        subject=S1,
        run_id=RUN_ID,
        started_at=T0,
    )
    assert done.state == state
    assert not done.result.applied
    [conflict] = done.result.conflicts
    assert (conflict.kept_run, conflict.dropped_run, conflict.dropped_value) == (
        OTHER_RUN,
        RUN_ID,
        5,
    )
    assert "started later" in done.result.not_applied[0].reason


def test_applying_a_run_twice_changes_nothing():
    state = base_state()
    updates = [update(0, f"{LEVELS}/A", 5, basis=state_revision(state))]
    once = apply_subject_state(state, updates, subject=S1, run_id=RUN_ID, started_at=T0)
    twice = apply_subject_state(
        once.state, updates, subject=S1, run_id=RUN_ID, started_at=T0
    )
    assert twice.state == once.state
    assert not twice.result.applied
    assert twice.result.not_applied[0].reason == "already applied"


def test_merge_and_append_ops():
    state = base_state()
    rev = state_revision(state)
    done = apply_subject_state(
        state,
        [
            update(
                0,
                "/state/tasks/task_a/curriculum",
                {"levels": {"B": 2}},
                basis=rev,
                op="merge",
            ),
            update(
                1, "/state/tasks/task_a/history", {"level": 5}, basis=rev, op="append"
            ),
        ],
        subject=S1,
        run_id=RUN_ID,
        started_at=T0,
    )
    task = done.state["tasks"]["task_a"]
    assert task["curriculum"]["levels"] == {"A": 4, "B": 2}
    assert task["history"] == [{"level": 5}]


@pytest.mark.parametrize(
    "path", ["/state/updated/run_id", "/settings/x", "/state/tasks"]
)
def test_paths_outside_task_state_are_refused(path):
    with pytest.raises(ValueError, match="not below"):
        apply_subject_state(
            base_state(),
            [update(0, path, 1, basis="x")],
            subject=S1,
            run_id=RUN_ID,
            started_at=T0,
        )


def test_other_targets_are_reported_not_applied():
    box = update(0, "/state/tasks/x/y", 1, basis="x").model_copy(
        update={"target": StateTarget(kind="box", name="box-a")}
    )
    done = apply_subject_state(
        base_state(), [box], subject=S1, run_id=RUN_ID, started_at=T0
    )
    assert not done.result.applied and "box box-a" in done.result.not_applied[0].reason


def test_conflicts_become_run_result_warnings():
    marker = {"run_id": OTHER_RUN, "started_at": T0.isoformat(), "revision": "r"}
    done = apply_subject_state(
        base_state(9, marker),
        [update(0, f"{LEVELS}/A", 5, basis="old", before=4)],
        subject=S1,
        run_id=RUN_ID,
        started_at=T0 + timedelta(seconds=1),
    )
    result = RunResult(run_id=RUN_ID, kind="session", status="complete")
    result = result.with_state_apply(done.result)
    assert [w.code for w in result.warnings] == [STATE_CONFLICT]
    assert result.warnings[0].data["dropped_run"] == OTHER_RUN


# --- files connector --------------------------------------------------------------------


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "cfg"
    convert_tree(TREE, root)
    return root


def _resolved(tree, setup, subject, task, **kw):
    """A run of the master document in ``tree``, with the stand-in package."""
    req = request(setup, subject, task, **kw)
    res = resolve_layered(
        load_layered(tree),
        req,
        package_defaults=PACKAGE_DEFAULTS[task],
        task_version=TASK_VERSIONS[task],
        package_versions=PACKAGES,
    )
    return res.run, res.provenance


@pytest.fixture
def connector(tmp_path, tree):
    session = tmp_path / "session"
    session.mkdir()
    return FilesConnector(session, "base", config_root=tree)


def test_connector_implements_the_protocol(connector):
    assert isinstance(connector, OutputConnector)


def test_run_record_names_what_chose_where_state_goes(tree):
    run, _ = _resolved(tree, "setup-a", S1, "task_a")
    record = RunRecord(
        request=request("setup-a", S1, "task_a"),
        resolved=run,
        state_write="return",
        state_write_from="--state-to",
    )
    back = RunRecord.from_json(record.to_json())
    assert (back.state_write, back.state_write_from) == ("return", "--state-to")
    assert back.schema_version == "1.3"
    # a 1.1 record has no state_write_from and still reads
    old = json.loads(record.to_json())
    old["schema_version"] = "1.1"
    del old["state_write_from"]
    assert RunRecord.from_json(json.dumps(old)).state_write_from is None


def test_run_record_carries_prechecks_outside_the_hash(tree):
    run, _ = _resolved(tree, "setup-a", S1, "task_a")
    prechecks = Prechecks(
        checked_at=T0,
        simulated=False,
        ok=False,
        checks=[
            Precheck(
                device="bpod",
                check="serial open",
                result="fail",
                required=True,
                seconds=0.01,
                detail="port not accessible",
            ),
            Precheck(
                device="labwatch",
                check="tcp connect",
                result="warn",
                required=False,
                seconds=1.0,
            ),
        ],
    )
    plain = RunRecord(request=request("setup-a", S1, "task_a"), resolved=run)
    record = RunRecord(
        request=request("setup-a", S1, "task_a"), resolved=run, prechecks=prechecks
    )
    back = RunRecord.from_json(record.to_json())
    assert back.prechecks == prechecks
    assert back.payload_sha256 == plain.payload_sha256
    assert plain.prechecks is None
    with pytest.raises(ValidationError, match="result"):
        Precheck(device="x", check="y", result="maybe", required=True, seconds=0)
    # a 1.2 record has no prechecks and still reads
    old = json.loads(plain.to_json())
    old["schema_version"] = "1.2"
    del old["prechecks"]
    assert RunRecord.from_json(json.dumps(old)).prechecks is None


def test_run_and_bound_records_are_written_once(tree, connector):
    run, _ = _resolved(tree, "setup-a", S1, "task_a")
    record = RunRecord(request=request("setup-a", S1, "task_a"), resolved=run)
    path = connector.store_run(record)
    assert path.endswith("base.msw.run.json")
    assert RunRecord.from_json(connector.path("run").read_text()) == record
    with pytest.raises(FileExistsError):
        connector.store_run(record)
    bound = BoundRecord(run_id=RUN_ID, payload_sha256=run.payload_sha256, bound_at=T0)
    connector.store_bound(bound)
    with pytest.raises(FileExistsError):
        connector.store_bound(bound)
    assert set(connector.files) == {"run", "bound", "state"}


def test_state_lines_are_appended_in_order(connector):
    updates = [update(i, f"{LEVELS}/A", 5 + i, basis="r") for i in range(3)]
    for u in updates:
        connector.record_state(u)
    assert read_state_text(connector.path("state").read_text()) == updates
    with pytest.raises(ValueError, match="expected 3"):
        connector.record_state(update(5, f"{LEVELS}/A", 1, basis="r"))
    with pytest.raises(ValueError, match="of run"):
        connector.record_state(update(3, f"{LEVELS}/A", 1, basis="r", run=OTHER_RUN))


def test_state_file_is_created_exclusively(tmp_path, tree):
    (tmp_path / "base.msw.state.jsonl").write_text("", encoding="utf-8")
    connector = FilesConnector(tmp_path, "base", config_root=tree)
    with pytest.raises(FileExistsError):
        connector.record_state(update(0, f"{LEVELS}/A", 1, basis="r"))


def test_apply_writes_state_that_the_next_resolve_reads(tree, connector):
    run, _ = _resolved(tree, "setup-a", S1, "task_a")
    updates = [
        update(
            0,
            "/state/tasks/task_a/curriculum/level",
            13,
            basis=run.state_revision,
            before=12,
        )
    ]
    applied = connector.apply_state(updates, run_id=RUN_ID, started_at=T0)
    assert applied.applied == [updates[0].update_uuid] and not applied.conflicts
    assert (tree / "state" / f"{S1}.yaml").is_file()
    again, prov = _resolved(tree, "setup-a", S1, "task_a", run_id=str(uuid.uuid4()))
    assert again.state["curriculum"]["level"] == 13
    assert prov["/state/curriculum/level"].file == f"state/{S1}.yaml"
    marker = load_layered(tree).document.subjects[S1].state.updated
    assert marker is not None and marker.revision == again.state_revision
    # The same run applied again changes nothing.
    second = connector.apply_state(updates, run_id=RUN_ID, started_at=T0)
    assert not second.applied


def test_apply_without_config_root_applies_nothing(tmp_path):
    connector = FilesConnector(tmp_path, "base")
    applied = connector.apply_state(
        [update(0, f"{LEVELS}/A", 1, basis="r")], run_id=RUN_ID, started_at=T0
    )
    assert isinstance(applied, StateApply)
    assert applied.not_applied[0].reason == "no config store"


# --- valve calibrations ------------------------------------------------------------------

VALVE2 = "/valves/2/calibration"


def calibration(at: str, run: str | None = RUN_ID, scale: float = 1.0) -> dict:
    from murineshiftwork.components import ValveCalibration

    points = [[0.01, 0.6 * scale], [0.05, 4.1 * scale], [0.15, 12.5 * scale]]
    cal = ValveCalibration.from_pairs(
        points,
        substance="water",
        measured_at=datetime.fromisoformat(at),
        provenance={"source": "procedure", "run_id": run},
    )
    return cal.model_dump(mode="json", exclude_none=True)


def cal_update(
    seq, value, *, before=None, valve=VALVE2, box="box-a", machine="machine-a"
):
    return StateUpdate(
        run_id=RUN_ID,
        seq=seq,
        at=T0,
        target=StateTarget(kind="box", name=box, id=machine),
        path=valve,
        value=value,
        before=before,
    )


def test_a_calibration_is_written_to_the_machine_fragment_and_read_back(
    tree, connector
):
    original = load_layered(tree).document.machines["machine-a"].boxes["box-a"]
    before = original.valves[2].calibration.model_dump(mode="json", exclude_none=True)
    new = calibration("2026-12-01T09:00:00+00:00")
    done = connector.apply_state(
        [cal_update(0, new, before=before)], run_id=RUN_ID, started_at=T0
    )
    assert len(done.applied) == 1 and not done.conflicts
    fragment = tree / "state" / "machines.machine-a.yaml"
    assert fragment.is_file()
    box = load_layered(tree).document.machines["machine-a"].boxes["box-a"]
    assert box.valves[2].calibration.provenance.run_id == RUN_ID
    # the other valves keep the machine file's calibrations
    assert box.valves[1].calibration == original.valves[1].calibration
    # applying the same run again changes nothing
    again = connector.apply_state(
        [cal_update(0, new, before=before)], run_id=RUN_ID, started_at=T0
    )
    assert not again.applied and again.not_applied[0].reason == "already applied"


def test_a_second_calibration_keeps_the_first_in_the_fragment(tree, connector):
    connector.apply_state(
        [cal_update(0, calibration("2026-12-01T09:00:00+00:00"))],
        run_id=RUN_ID,
        started_at=T0,
    )
    other = FilesConnector(connector.session_dir, "base2", config_root=tree)
    later = str(uuid.uuid4())
    update1 = cal_update(
        0,
        calibration("2026-12-02T09:00:00+00:00", run=later),
        valve="/valves/1/calibration",
    )
    update1 = update1.model_copy(update={"run_id": later})
    other.apply_state([update1], run_id=later, started_at=T0)
    box = load_layered(tree).document.machines["machine-a"].boxes["box-a"]
    assert box.valves[2].calibration.provenance.run_id == RUN_ID
    assert box.valves[1].calibration.provenance.run_id == later


def test_a_conflict_keeps_the_calibration_measured_later():
    from murineshiftwork.output.calibration_apply import apply_box_calibrations

    stored = calibration("2026-12-05T09:00:00+00:00", run=OTHER_RUN)
    started_from = calibration("2026-11-01T09:00:00+00:00", run=OTHER_RUN, scale=0.9)
    older = calibration("2026-12-01T09:00:00+00:00")
    done = apply_box_calibrations(
        {"2": stored}, [cal_update(0, older, before=started_from)], run_id=RUN_ID
    )
    assert done.calibrations["2"] == stored and not done.result.applied
    [conflict] = done.result.conflicts
    assert (conflict.kept_run, conflict.dropped_run) == (OTHER_RUN, RUN_ID)
    newer = calibration("2026-12-09T09:00:00+00:00")
    done = apply_box_calibrations(
        {"2": stored}, [cal_update(0, newer, before=started_from)], run_id=RUN_ID
    )
    assert done.calibrations["2"]["measured_at"].startswith("2026-12-09")
    assert done.result.conflicts[0].kept_run == RUN_ID


def test_a_calibration_the_run_started_from_is_no_conflict_without_defaults():
    from murineshiftwork.output.calibration_apply import apply_box_calibrations

    measured = calibration("2026-11-01T09:00:00+00:00", run=OTHER_RUN)
    started_from = {k: v for k, v in measured.items() if k != "fit"}
    stored = {**started_from, "fit": {"model": "exponential"}}  # the model's default
    new = calibration("2026-12-01T09:00:00+00:00")
    done = apply_box_calibrations(
        {"2": stored}, [cal_update(0, new, before=started_from)], run_id=RUN_ID
    )
    assert done.result.applied and not done.result.conflicts


@pytest.mark.parametrize(
    ("kw", "match"),
    [
        ({"valve": "/valves/2/fit"}, "not /valves/<n>/calibration"),
        ({"value": {"points": []}}, "validation error"),
    ],
)
def test_a_calibration_update_must_be_a_whole_valve_calibration(kw, match):
    from murineshiftwork.output.calibration_apply import apply_box_calibrations

    value = kw.pop("value", calibration("2026-12-01T09:00:00+00:00"))
    with pytest.raises((ValueError, ValidationError), match=match):
        apply_box_calibrations({}, [cal_update(0, value, **kw)], run_id=RUN_ID)


def test_an_unknown_valve_is_not_applied(tree, connector):
    done = connector.apply_state(
        [
            cal_update(
                0,
                calibration("2026-12-01T09:00:00+00:00"),
                valve="/valves/9/calibration",
            )
        ],
        run_id=RUN_ID,
        started_at=T0,
    )
    assert not done.applied and "no valve 9" in done.not_applied[0].reason
    assert not list((tree / "state").glob("*.yaml"))


# --- state lock and orphan state ----------------------------------------------------------


def test_concurrent_applies_to_one_subject_keep_both(tree, tmp_path):
    import threading

    run_a, run_b = RUN_ID, OTHER_RUN
    basis = state_revision(
        load_layered(tree).document.subjects[S1].state.model_dump(mode="json")
    )
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def apply(run: str, task: str) -> None:
        folder = tmp_path / run
        folder.mkdir()
        connector = FilesConnector(folder, "base", config_root=tree)
        try:
            barrier.wait()
            connector.apply_state(
                [update(0, f"/state/tasks/{task}/level", 7, basis=basis, run=run)],
                run_id=run,
                started_at=T0,
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [
        threading.Thread(target=apply, args=(run_a, "task_x")),
        threading.Thread(target=apply, args=(run_b, "task_y")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    tasks = load_layered(tree).document.subjects[S1].state.tasks
    assert {"task_x", "task_y"} <= set(tasks)


def test_state_lock_file_is_ignored_by_the_loader(tree, connector):
    connector.apply_state(
        [update(0, "/state/tasks/task_x/level", 1, basis="r")],
        run_id=RUN_ID,
        started_at=T0,
    )
    assert (tree / "state" / ".lock").is_file()
    from murineshiftwork.config.loader import tree_files

    assert all(p.suffix == ".yaml" for p in tree_files(tree))
    load_layered(tree)


def test_state_of_a_removed_subject_is_skipped_with_a_warning(tree):
    state = tree / "state"
    state.mkdir(exist_ok=True)
    orphan = state / "gone_subject.yaml"
    orphan.write_text(
        "schema_version: 3\nsubjects:\n  gone_subject:\n    state:\n"
        "      tasks:\n        task_a:\n          level: 3\n",
        encoding="utf-8",
    )
    loaded = load_layered(tree)
    assert "gone_subject" not in loaded.document.subjects
    messages = [str(w) for w in loaded.warnings if w.code == "orphan-state"]
    assert len(messages) == 1 and "state/gone_subject.yaml" in messages[0]


def test_a_broken_state_file_is_named_in_the_error(tree):
    from murineshiftwork.config.errors import ConfigError

    state = tree / "state"
    state.mkdir(exist_ok=True)
    (state / f"{S1}.yaml").write_text(
        f"schema_version: 3\nsubjects:\n  {S1}:\n    state:\n      tasks: 5\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match=f"state/{S1}.yaml"):
        load_layered(tree)


# --- one state file per subject, and state returned instead of written ------------------


def test_state_is_written_into_the_state_file_that_holds_the_subject(tree, connector):
    (tree / "state").mkdir(exist_ok=True)
    held = tree / "state" / "cohort.yaml"
    held.write_text(
        f"schema_version: 3\nsubjects:\n  {S1}:\n    state:\n      tasks:\n"
        "        task_a: {curriculum: {level: 12}}\n",
        encoding="utf-8",
    )
    run, _ = _resolved(tree, "setup-a", S1, "task_a")
    path = "/state/tasks/task_a/curriculum/level"
    done = connector.apply_state(
        [update(0, path, 13, basis=run.state_revision, before=12)],
        run_id=RUN_ID,
        started_at=T0,
    )
    assert len(done.applied) == 1
    assert sorted(p.name for p in (tree / "state").glob("*.yaml")) == ["cohort.yaml"]
    again, prov = _resolved(tree, "setup-a", S1, "task_a", run_id=str(uuid.uuid4()))
    assert again.state["curriculum"]["level"] == 13
    assert prov["/state/curriculum/level"].file == "state/cohort.yaml"


def test_returned_state_writes_nothing_and_reads_back_as_a_state_source(tree, tmp_path):
    from murineshiftwork.output.run_state import returned_state

    config = load_layered(tree)
    run, _ = _resolved(tree, "setup-a", S1, "task_a")
    before = sorted(p.relative_to(tree) for p in tree.rglob("*"))
    original = config.document.machines["machine-a"].boxes["box-a"]
    cal_before = original.valves[2].calibration.model_dump(
        mode="json", exclude_none=True
    )
    updates = [
        update(0, "/state/tasks/task_a/curriculum/level", 13, basis=run.state_revision),
        cal_update(1, calibration("2026-12-01T09:00:00+00:00"), before=cal_before),
    ]
    back = returned_state(
        config.document,
        updates,
        subject=S1,
        basis=run.state_revision,
        run_id=RUN_ID,
        started_at=T0,
    )
    assert sorted(p.relative_to(tree) for p in tree.rglob("*")) == before
    assert len(back.apply.applied) == 2 and back.basis == run.state_revision
    assert set(back.document) == {"schema_version", "subjects", "machines"}
    valves = back.document["machines"]["machine-a"]["boxes"]["box-a"]["valves"]
    assert valves[2]["calibration"]["provenance"]["run_id"] == RUN_ID
    # submitted with the next run, it is that run's state and its basis
    state_file = tmp_path / "returned.yaml"
    state_file.write_text(yaml.safe_dump(back.document), encoding="utf-8")
    res = resolve_layered(
        load_layered(tree, [state_file]),
        request("setup-a", S1, "task_a", state_basis=back.revision),
        package_defaults=PACKAGE_DEFAULTS["task_a"],
        task_version=TASK_VERSIONS["task_a"],
    )
    assert res.run.state["curriculum"]["level"] == 13
    assert res.run.state_revision == back.revision


def test_a_run_result_carries_the_returned_state():
    from murineshiftwork.session_model import ReturnedState, RunResult

    result = RunResult(
        run_id=RUN_ID,
        kind="session",
        status="complete",
        ok=True,
        returned_state=ReturnedState(subject=S1, basis="a", revision="b"),
    )
    back = RunResult.from_json(result.to_json())
    assert back.returned_state == result.returned_state
    assert back.schema_version == "1.1"


def test_the_host_policy_may_fix_where_state_goes():
    from murineshiftwork.config.host import parse_host_file

    host = parse_host_file(
        {"schema_version": 3, "machine": "m", "policy": {"state_write": "return"}}
    )
    assert host.policy.state_write == "return"
    assert (
        parse_host_file({"schema_version": 3, "machine": "m"}).policy.state_write
        is None
    )
    with pytest.raises(Exception, match="state_write"):
        parse_host_file(
            {"schema_version": 3, "machine": "m", "policy": {"state_write": "disk"}}
        )
