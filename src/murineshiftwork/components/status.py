"""The one status vocabulary for runs and acquisitions.

Every status msw writes (session manifest entries, camera groups, run results) is one
of these words:

| status | meaning |
|---|---|
| ``running`` | written at start; still there after exit means the process died |
| ``complete`` | the task reached its own end (a trial limit, a procedure's last step) |
| ``stopped`` | the operator ended it; the normal end of a task with no trial limit |
| ``aborted`` | the task raised and the run ended on the error |
| ``interrupted`` | the process died; set when a later run finds the stale ``running`` |
| ``partial`` | some parts recorded and some failed (a camera group with failed cameras) |
| ``failed`` | nothing usable was recorded (a camera group with no camera recording) |

Older files use the same seven words: the acquisition statuses of the session manifest
and the camera group statuses are this list, so reading them needs no mapping. A word
outside the list is refused by :func:`check_status`.
"""

from __future__ import annotations

from typing import Final, Literal, TypeGuard, get_args

Status = Literal[
    "running",
    "complete",
    "stopped",
    "aborted",
    "interrupted",
    "partial",
    "failed",
]
"""A run or acquisition status."""

STATUSES: Final[tuple[str, ...]] = get_args(Status)
"""Every status, in the order of the table above."""

ENDED_OK: Final[tuple[str, ...]] = ("complete", "stopped", "partial")
"""Statuses of a run that ended with usable data (``partial`` has the data of the
parts that worked)."""

ENDED: Final[tuple[str, ...]] = tuple(s for s in STATUSES if s != "running")
"""Statuses of a run that is over."""


def is_status(value: object) -> TypeGuard[Status]:
    """Return whether ``value`` is a status word."""
    return isinstance(value, str) and value in STATUSES


def check_status(value: object) -> Status:
    """Return ``value`` as a status.

    Raises:
        ValueError: if ``value`` is not one of :data:`STATUSES`.
    """
    if not is_status(value):
        raise ValueError(f"unknown status {value!r}; expected one of {STATUSES}")
    return value
