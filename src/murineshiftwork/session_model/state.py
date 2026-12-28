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

from murineshiftwork.components import register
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


@register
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

    model: Literal["msw.state_updates"] = "msw.state_updates"
    schema_version: str = "1.0"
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
        RegistryError: a line is not ``msw.state_updates`` 1.x.
    """
    updates = [StateUpdate.from_line(line) for line in text.split("\n")[:-1] if line]
    for i, update in enumerate(updates):
        if update.seq != i or update.run_id != updates[0].run_id:
            raise ValueError(
                f"line {i}: expected seq {i} of run {updates[0].run_id}, "
                f"got seq {update.seq} of run {update.run_id}"
            )
    return updates


class StateConflict(DataModel):
    """Two runs changed the same state; the one that started later was kept.

    Attributes:
        update_uuid: the update of this run that met the conflict.
        target: the entity written to.
        path: JSON pointer into the target.
        kept_run: the run whose value stays.
        dropped_run: the run whose value was replaced or not applied; ``None``
            when the store does not record which run wrote its value.
        dropped_value: the value that lost.
    """

    update_uuid: UuidStr
    target: StateTarget
    path: str
    kept_run: str | None
    dropped_run: str | None
    dropped_value: Any = None


class NotApplied(DataModel):
    """An update the applier did not apply, and why."""

    update_uuid: UuidStr
    reason: str


class StateApply(DataModel):
    """What applying one run's state updates did (the session file's ``state_apply``).

    Attributes:
        applied: ids of the updates applied, in order.
        conflicts: every conflict met, whichever run won it.
        not_applied: updates left out: lost a conflict, already applied, or
            for a target this applier does not write.
    """

    applied: list[UuidStr] = Field(default_factory=list)
    conflicts: list[StateConflict] = Field(default_factory=list)
    not_applied: list[NotApplied] = Field(default_factory=list)


class ReturnedState(DataModel):
    """The state a run returns instead of writing it (``state_write: return``).

    The requester stores ``document`` and submits it with its next run as a state
    source, with ``revision`` as the request's ``state_basis``.

    Attributes:
        subject: the run's subject; ``None`` for a run without one.
        basis: the state revision the run started from.
        revision: the subject's state revision in ``document``.
        document: a state document, the shape of a ``state/`` file: the
            subject's whole state branch and the valve calibrations the run set.
            It holds state only, never a setting, endpoint or secret.
        apply: what applying the run's updates did.
    """

    subject: str | None = None
    basis: str | None = None
    revision: str | None = None
    document: dict[str, Any] = Field(default_factory=dict)
    apply: StateApply = Field(default_factory=StateApply)
