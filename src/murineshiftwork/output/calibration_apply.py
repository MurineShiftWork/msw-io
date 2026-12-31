"""Apply one run's valve calibrations to the calibrations a store holds.

A calibration procedure never writes config. It emits a :class:`StateUpdate` per
valve it measured: target ``{kind: box, name: <box>, id: <machine>}``, path
``/valves/<n>/calibration``, op ``set``, value a whole :class:`ValveCalibration`
(points, stored fit, ``provenance.run_id``). Whoever started the run applies them;
the files connector writes them to the machine's calibration fragment.

A calibration is replaced whole, never merged: points and fit belong together.

**Conflicts.** The update's ``before`` is the calibration the run started from. When
the store holds another one now, another run calibrated the valve in between: the
calibration measured later (``measured_at``) stays, and the conflict is recorded
with the one that lost.

**Idempotency.** A stored calibration whose ``provenance.run_id`` is this run's was
applied before; the update is reported as not applied.

The function is pure: it takes the current calibrations of one box as JSON data
(``{valve: calibration}``) and returns the new ones.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from murineshiftwork.components import ValveCalibration
from murineshiftwork.config.merge import from_pointer
from murineshiftwork.session_model.state import (
    NotApplied,
    StateApply,
    StateConflict,
    StateUpdate,
)


@dataclass(frozen=True)
class AppliedCalibrations:
    """The new calibrations of one box (``{valve: calibration}``) and the record."""

    calibrations: dict[str, Any]
    result: StateApply


def calibration_valve(update: StateUpdate) -> str:
    """The valve of a calibration update (``/valves/<n>/calibration``).

    Raises:
        ValueError: another path, or an op other than ``set``.
    """
    path = from_pointer(update.path)
    if len(path) != 3 or path[0] != "valves" or path[2] != "calibration":
        raise ValueError(
            f"calibration update path {update.path!r} is not /valves/<n>/calibration"
        )
    if update.op != "set":
        raise ValueError(f"{update.path}: a calibration is set whole, not {update.op}")
    return path[1]


def apply_box_calibrations(
    current: Mapping[str, Any],
    updates: Sequence[StateUpdate],
    *,
    run_id: str,
) -> AppliedCalibrations:
    """Apply one run's calibration updates of one box.

    Args:
        current: the box's calibrations now, valve to calibration (JSON data).
        updates: this run's updates for the box.
        run_id: this run's id.

    Raises:
        ValueError: a path, op or value that is not a valve calibration.
    """
    new = copy.deepcopy(dict(current))
    applied: list[str] = []
    conflicts: list[StateConflict] = []
    not_applied: list[NotApplied] = []
    for update in updates:
        valve = calibration_valve(update)
        value = ValveCalibration.model_validate(update.value).model_dump(
            mode="json", exclude_none=True
        )
        stored = new.get(valve)
        if stored is not None and _run_of(stored) == run_id:
            not_applied.append(
                NotApplied(update_uuid=update.update_uuid, reason="already applied")
            )
            continue
        if stored is not None and not _same(stored, update.before):
            newer = _measured(value) >= _measured(stored)
            conflicts.append(
                StateConflict(
                    update_uuid=update.update_uuid,
                    target=update.target,
                    path=update.path,
                    kept_run=run_id if newer else _run_of(stored),
                    dropped_run=_run_of(stored) if newer else run_id,
                    dropped_value=stored if newer else value,
                )
            )
            if not newer:
                not_applied.append(
                    NotApplied(
                        update_uuid=update.update_uuid,
                        reason="the valve holds a calibration measured later",
                    )
                )
                continue
        new[valve] = value
        applied.append(update.update_uuid)
    return AppliedCalibrations(
        new, StateApply(applied=applied, conflicts=conflicts, not_applied=not_applied)
    )


def _same(stored: Mapping[str, Any], before: Any) -> bool:
    """Whether the stored calibration is the one the run started from, compared
    as calibrations: the stored one carries the model's defaults (``fit.model``)
    that the run's bound view may leave out."""
    if before is None:
        return False
    try:
        return _canonical(stored) == _canonical(before)
    except ValueError:
        return stored == before


def _canonical(calibration: Any) -> Any:
    return ValveCalibration.model_validate(calibration).model_dump(
        mode="json", exclude_none=True
    )


def _run_of(calibration: Mapping[str, Any]) -> str | None:
    return (calibration.get("provenance") or {}).get("run_id")


def _measured(calibration: Mapping[str, Any]) -> datetime:
    return datetime.fromisoformat(str(calibration["measured_at"]))
