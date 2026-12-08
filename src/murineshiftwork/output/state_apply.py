"""Apply one run's state updates to a subject's state branch.

A run never writes config. It emits :class:`StateUpdate` records; whoever started the
run applies them to its store after the run, here to the ``state`` branch of one
subject (``subjects.<s>.state``: ``tasks.<task>...`` plus the ``updated`` marker).
The function is pure: it takes the branch as JSON data and returns a new one.

**Conflicts.** Each update names, as ``basis``, the state revision the run resolved
with. The applier compares it with the revision of the branch it holds now:

- Same revision: nothing changed in between; the update applies.
- Another revision, but the value at the update's path is still the run's
  ``before``: another run changed other paths only; the update applies.
- Another revision and a different value at the path: two runs changed the same
  state. The run that *started* later wins (start times, not write times, because
  hosts' clocks and run lengths differ): a later run applies over the stored value,
  an earlier run's update is not applied. Either way the conflict is recorded,
  with the value that lost.

A run's updates are one batch: the revision is compared once, at the start, and a
path decided once is decided for the rest of the batch (a level written three times
by one run is one conflict, not three).

**Idempotency.** When the branch's ``updated`` marker already names this run, the
batch was applied before and nothing changes; every update is reported as not
applied, never applied twice.

After a batch that applied anything, the marker is replaced with this run's id, its
start and the new revision.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from murineshiftwork.config.merge import from_pointer
from murineshiftwork.config.models import state_revision
from murineshiftwork.session_model.state import (
    NotApplied,
    StateApply,
    StateConflict,
    StateUpdate,
)

_MISSING = object()


@dataclass(frozen=True)
class AppliedState:
    """The new state branch (JSON data) and the record of what was done."""

    state: dict[str, Any]
    result: StateApply


def apply_subject_state(
    state: Mapping[str, Any] | None,
    updates: Sequence[StateUpdate],
    *,
    subject: str,
    run_id: str,
    started_at: datetime,
) -> AppliedState:
    """Apply the updates of one run that target ``subject`` to its state branch.

    Args:
        state: the subject's state branch as JSON data (``{"tasks": ...,
            "updated": ...}``); ``None`` for a subject without state.
        updates: the run's updates, in ``seq`` order. Updates for other targets
            are reported as not applied.
        subject: the subject key the branch belongs to.
        run_id: the run the updates belong to.
        started_at: the run's start, with its zone.

    Raises:
        ValueError: for an update of another run, a path outside
            ``/state/tasks/``, a ``started_at`` without a zone, or an operation
            that does not fit the value at its path.
    """
    if started_at.tzinfo is None:
        raise ValueError("started_at needs a time zone")
    new = copy.deepcopy(dict(state or {}))
    applied: list[str] = []
    conflicts: list[StateConflict] = []
    not_applied: list[NotApplied] = []
    marker = new.get("updated") or {}
    revision = state_revision(new)

    mine = []
    for update in updates:
        if update.run_id != run_id:
            raise ValueError(f"update seq {update.seq} is of run {update.run_id}")
        if update.target.kind != "subject" or update.target.name != subject:
            not_applied.append(
                NotApplied(
                    update_uuid=update.update_uuid,
                    reason=f"target {update.target.kind} {update.target.name} is "
                    "not this subject's state",
                )
            )
            continue
        mine.append(update)

    if marker.get("run_id") == run_id:
        not_applied += [
            NotApplied(update_uuid=u.update_uuid, reason="already applied")
            for u in mine
        ]
        return AppliedState(new, StateApply(not_applied=not_applied))

    later = _started_later(started_at, marker.get("started_at"))
    decided: dict[tuple[str, ...], bool] = {}
    for update in mine:
        path = _state_path(update.path)
        if path not in decided:
            current = _get(new, path)
            stale = update.basis != revision
            same = current is not _MISSING and current == update.before
            if update.before is None and current is _MISSING:
                same = True
            if not stale or same:
                decided[path] = True
            else:
                decided[path] = later
                conflicts.append(
                    StateConflict(
                        update_uuid=update.update_uuid,
                        target=update.target,
                        path=update.path,
                        kept_run=run_id if later else marker.get("run_id"),
                        dropped_run=marker.get("run_id") if later else run_id,
                        dropped_value=(
                            (None if current is _MISSING else current)
                            if later
                            else update.value
                        ),
                    )
                )
        if decided[path]:
            _apply(new, path, update)
            applied.append(update.update_uuid)
        else:
            not_applied.append(
                NotApplied(
                    update_uuid=update.update_uuid,
                    reason="a run that started later changed this state",
                )
            )

    if applied:
        new["updated"] = {
            "run_id": run_id,
            "started_at": started_at.isoformat(),
            "revision": state_revision(new),
        }
    result = StateApply(applied=applied, conflicts=conflicts, not_applied=not_applied)
    return AppliedState(new, result)


def _started_later(started_at: datetime, other: str | None) -> bool:
    if other is None:
        return True
    return started_at >= datetime.fromisoformat(other)


def _state_path(pointer: str) -> tuple[str, ...]:
    path = from_pointer(pointer)
    if len(path) < 3 or path[:2] != ("state", "tasks"):
        raise ValueError(
            f"state update path {pointer!r} is not below /state/tasks/<task>"
        )
    return path[1:]


def _get(data: Mapping[str, Any], path: tuple[str, ...]) -> Any:
    cur: Any = data
    for key in path:
        if not isinstance(cur, Mapping) or key not in cur:
            return _MISSING
        cur = cur[key]
    return cur


def _apply(data: dict[str, Any], path: tuple[str, ...], update: StateUpdate) -> None:
    parent = data
    for key in path[:-1]:
        nxt = parent.get(key)
        if nxt is None:
            nxt = parent[key] = {}
        if not isinstance(nxt, dict):
            raise ValueError(f"{update.path}: {key!r} holds a value, not a mapping")
        parent = nxt
    leaf = path[-1]
    value = copy.deepcopy(update.value)
    if update.op == "set":
        parent[leaf] = value
    elif update.op == "merge":
        if not isinstance(value, dict):
            raise ValueError(f"{update.path}: merge needs a mapping value")
        target = parent.setdefault(leaf, {})
        if not isinstance(target, dict):
            raise ValueError(f"{update.path}: merge onto a value, not a mapping")
        _deep_update(target, value)
    else:
        target = parent.setdefault(leaf, [])
        if not isinstance(target, list):
            raise ValueError(f"{update.path}: append onto a value, not a list")
        target.append(value)


def _deep_update(dst: dict[str, Any], src: Mapping[str, Any]) -> None:
    for key, value in src.items():
        if isinstance(value, Mapping) and isinstance(dst.get(key), dict):
            _deep_update(dst[key], value)
        else:
            dst[key] = copy.deepcopy(value)
