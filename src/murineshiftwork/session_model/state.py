"""State updates (``<base>.msw.state.jsonl``, model ``msw.state_updates`` 1.0).

A run never writes config directly. Every change it makes to state (a subject's
curriculum level, a valve calibration, a stage position) is a ``StateUpdate``,
appended to the run's ``state.jsonl`` and returned with the run's result; whoever
started the run applies them to its config store. The lines are the record, the
config's state branch is a cache rebuilt from them.

Each line declares ``model`` and ``schema_version`` itself, because updates also
travel without the file (in a run result, through a server's connector) and must
be readable there alone.

Order and conflicts: ``seq`` is monotonic per run. ``basis`` is the state revision
the run started from (the resolved run's ``state_revision``). An applier that finds
another revision in its store applies the documented rule (the run that started
later wins) and records the conflict; it never applies silently over it.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal, Self

from pydantic import AwareDatetime, Field, field_validator

from murineshiftwork.session_model._standins import SCHEMA_VERSIONS
from murineshiftwork.session_model.base import (
    DataModel,
    UuidStr,
    VersionedFile,
    dumps_line,
    loads_strict,
)

STATE_TARGET_KINDS = ("subject", "box", "device", "machine")
"""Target kinds known today; the field is open so a plugin can add one."""


class StateTarget(DataModel):
    """The config entity an update writes to: ``subjects.<name>`` for a subject."""

    kind: str
    name: str
    id: str | None = None


class StateUpdate(VersionedFile):
    """One state change made by a run.

    Attributes:
        run_id: the run that made it (for a session, its ``session_uuid``).
        seq: 0-based, monotonic within the run.
        at: wall time of the change, with its zone. Runs are ordered by their
            start, not by ``at`` across hosts.
        target: the entity written to.
        path: JSON pointer into the target entity (``/state/tasks/sequence/
            curriculum/levels/A`` for a subject).
        op: ``set`` replaces the value, ``merge`` deep-merges a mapping,
            ``append`` adds to a list.
        value: the new value (strict JSON).
        basis: the state revision the run started from.
        before: the value at ``path`` when the run started, or ``None`` when the
            writer does not know it; lets an applier see that an update was
            already applied.
    """

    MODEL = "msw.state_updates"

    model: Literal["msw.state_updates"] = "msw.state_updates"
    schema_version: str = SCHEMA_VERSIONS["msw.state_updates"]
    run_id: UuidStr
    seq: int = Field(ge=0)
    at: AwareDatetime
    target: StateTarget
    path: str
    op: Literal["set", "merge", "append"] = "set"
    value: Any = None
    basis: str | None = None
    before: Any = None

    @field_validator("path")
    @classmethod
    def _json_pointer(cls, value: str) -> str:
        if not value.startswith("/") or value == "/":
            raise ValueError(f"path {value!r} is not a JSON pointer below the target")
        return value

    @property
    def update_uuid(self) -> str:
        """The update's id: uuid5 of the run id and ``state/<seq>``; applying the
        same update twice is recognisable by it."""
        return str(uuid.uuid5(uuid.UUID(self.run_id), f"state/{self.seq}"))

    def to_line(self) -> str:
        """Return the update as one line of strict JSON, without the newline."""
        return dumps_line(self.to_data())

    @classmethod
    def from_line(cls, line: str) -> Self:
        """Parse one ``state.jsonl`` line, checking its declaration first."""
        return cls.from_data(loads_strict(line))


def read_state_text(text: str) -> list[StateUpdate]:
    """Parse a whole ``state.jsonl``; a last line without newline is dropped.

    Raises:
        ValueError: ``seq`` not 0, 1, 2, ... or more than one ``run_id``.
        SchemaVersionError: a line is not ``msw.state_updates`` 1.x.
    """
    updates = [StateUpdate.from_line(line) for line in text.split("\n")[:-1] if line]
    for i, update in enumerate(updates):
        if update.seq != i or update.run_id != updates[0].run_id:
            raise ValueError(
                f"line {i}: expected seq {i} of run {updates[0].run_id}, "
                f"got seq {update.seq} of run {update.run_id}"
            )
    return updates
