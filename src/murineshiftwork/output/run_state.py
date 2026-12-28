"""Apply one run's state updates to a document, and the state a run returns.

A run's updates target subjects (their ``state`` branch) and boxes (their valves'
calibrations). :func:`apply_run_state` applies them to the state a document holds,
pure and without writing anything; the caller decides where the result goes:

- ``state_write: tree``: :class:`~murineshiftwork.output.files.FilesConnector`
  writes each changed branch into the config tree's ``state/`` under its lock.
- ``state_write: return``: nothing is written on disk. :func:`returned_state` turns
  the result into a state document (a fragment holding only state and valve
  calibrations, the shape of a ``state/`` file) with its new revision, which the
  run's result carries back to the requester. Submitted with the next run, it is
  read as any other state source.

The conflict rules are those of :func:`~.state_apply.apply_subject_state` and
:func:`~.calibration_apply.apply_box_calibrations`: an update based on another
revision applies where the value is still the one the run started from, and a
conflict is recorded, never applied silently.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from murineshiftwork.config import SCHEMA_VERSION
from murineshiftwork.config.models import state_revision
from murineshiftwork.output.calibration_apply import (
    apply_box_calibrations,
    calibration_valve,
)
from murineshiftwork.output.state_apply import apply_subject_state
from murineshiftwork.session_model.state import (
    NotApplied,
    ReturnedState,
    StateApply,
    StateConflict,
    StateUpdate,
)


@dataclass
class AppliedRunState:
    """What applying one run's updates changed.

    Attributes:
        subjects: subject to its whole new state branch, for each subject an
            update was applied to.
        calibrations: ``(machine, box)`` to the valves whose calibration an update
            set, valve to its new calibration.
        result: applied, conflicts and not applied, over every update.
    """

    subjects: dict[str, dict[str, Any]] = field(default_factory=dict)
    calibrations: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    result: StateApply = field(default_factory=StateApply)


def apply_run_state(
    document: Any,
    updates: Sequence[StateUpdate],
    *,
    run_id: str,
    started_at: datetime,
) -> AppliedRunState:
    """Apply a run's subject and calibration updates to the state ``document`` holds.

    Args:
        document: the config document (``ConfigDocument``): its subjects' state
            and its machines' valve calibrations are the state applied to.
        updates: the run's updates, in ``seq`` order.
        run_id: the run they belong to.
        started_at: the run's start, with its zone.

    Raises:
        ValueError: as :func:`apply_subject_state` and
            :func:`apply_box_calibrations`.
    """
    out = AppliedRunState()
    applied: list[str] = []
    conflicts: list[StateConflict] = []
    not_applied = [
        NotApplied(
            update_uuid=u.update_uuid,
            reason=f"{u.target.kind} state is not applied by msw",
        )
        for u in updates
        if u.target.kind not in ("subject", "box")
    ]
    boxes = sorted(
        {(u.target.id or "", u.target.name) for u in updates if u.target.kind == "box"}
    )
    for machine, box in boxes:
        own = [
            u
            for u in updates
            if u.target.kind == "box"
            and u.target.name == box
            and (u.target.id or "") == machine
        ]
        known = document.machines.get(machine)
        box_doc = known.boxes.get(box) if known is not None else None
        missing = [
            u
            for u in own
            if box_doc is None
            or calibration_valve(u) not in {str(n) for n in box_doc.valves}
        ]
        not_applied += [
            NotApplied(
                update_uuid=u.update_uuid,
                reason=f"no valve {calibration_valve(u)} in box {box!r} of machine "
                f"{machine!r}",
            )
            for u in missing
        ]
        own = [u for u in own if u not in missing]
        if not own or box_doc is None:
            continue
        current = {
            str(n): v.calibration.model_dump(mode="json", exclude_none=True)
            for n, v in box_doc.valves.items()
            if v is not None and v.calibration is not None
        }
        done = apply_box_calibrations(current, own, run_id=run_id)
        changed = {
            calibration_valve(u): done.calibrations[calibration_valve(u)]
            for u in own
            if u.update_uuid in done.result.applied
        }
        if changed:
            out.calibrations[(machine, box)] = changed
        applied += done.result.applied
        conflicts += done.result.conflicts
        not_applied += done.result.not_applied
    subjects = sorted({u.target.name for u in updates if u.target.kind == "subject"})
    for subject in subjects:
        own = [
            u
            for u in updates
            if u.target.kind == "subject" and u.target.name == subject
        ]
        if subject not in document.subjects:
            not_applied += [
                NotApplied(update_uuid=u.update_uuid, reason="unknown subject")
                for u in own
            ]
            continue
        state = document.subjects[subject].state.model_dump(
            mode="json", exclude_none=True
        )
        done = apply_subject_state(
            state, own, subject=subject, run_id=run_id, started_at=started_at
        )
        if done.result.applied:
            out.subjects[subject] = done.state
        applied += done.result.applied
        conflicts += done.result.conflicts
        not_applied += done.result.not_applied
    out.result = StateApply(
        applied=applied, conflicts=conflicts, not_applied=not_applied
    )
    return out


def state_fragment(
    subjects: Mapping[str, Mapping[str, Any]],
    calibrations: Mapping[tuple[str, str], Mapping[str, Any]],
) -> dict[str, Any]:
    """A state document: subjects' state branches and valve calibrations, in the
    shape of a ``state/`` file (and of a bundle entry of kind ``state``)."""
    fragment: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    if subjects:
        fragment["subjects"] = {
            name: {"state": dict(state)} for name, state in sorted(subjects.items())
        }
    for (machine, box), valves in sorted(calibrations.items()):
        box_valves = (
            fragment.setdefault("machines", {})
            .setdefault(machine, {})
            .setdefault("boxes", {})
            .setdefault(box, {})
            .setdefault("valves", {})
        )
        for valve, calibration in valves.items():
            key: int | str = int(valve) if str(valve).isdigit() else valve
            box_valves[key] = {"calibration": calibration}
    return fragment


def returned_state(
    document: Any,
    updates: Sequence[StateUpdate],
    *,
    subject: str | None,
    basis: str | None,
    run_id: str,
    started_at: datetime,
) -> ReturnedState:
    """The state a run returns instead of writing it (``state_write: return``).

    The document holds the run's subject's whole state after its updates (its
    state at the start when nothing applied) and every valve calibration the run
    set; ``revision`` is the new state revision of the subject.

    Raises:
        ValueError: as :func:`apply_run_state`.
    """
    done = apply_run_state(document, updates, run_id=run_id, started_at=started_at)
    subjects = dict(done.subjects)
    if (
        subject is not None
        and subject not in subjects
        and subject in (document.subjects or {})
    ):
        subjects[subject] = document.subjects[subject].state.model_dump(
            mode="json", exclude_none=True
        )
    state = subjects.get(subject) if subject is not None else None
    return ReturnedState(
        subject=subject,
        basis=basis,
        revision=state_revision(state) if state is not None else None,
        document=state_fragment(subjects, done.calibrations),
        apply=done.result,
    )
