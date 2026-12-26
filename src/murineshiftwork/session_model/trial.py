"""The trial rows file (``<base>.msw.trials.jsonl``, model ``msw.trials`` 2.0).

Line 1 is a ``TrialsHeader`` (the file declaration); every further line is one
``Trial``, appended once and never rewritten. Rows carry the keys that make each line
importable on its own (``session_uuid``, ``row``, ``trial_uuid``) and leave session
facts to the session file.

A row nests by meaning: ``params`` (what was chosen), ``states`` (task states over
the trial), ``events`` (task events, observed), ``outcome`` (what it means, derived),
``reward`` and ``t`` (shared components), ``hw`` (raw hardware export, verbatim apart
from strict JSON). ``params``, ``states`` and ``outcome`` are the task's slots: free
mappings here, typed per task by subclassing ``Trial`` and overriding the field::

    class SequenceTrial(Trial):
        params: SequenceTrialParams

A task not yet converted to the slots puts its whole row dict in ``info`` and leaves
the slots empty; the shared blocks (``t``, ``hw``, ``reward``, keys) are filled by the
framework either way.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from murineshiftwork.components import ClockName, Reward, TrialTime, register
from murineshiftwork.session_model.base import (
    READ_CONTEXT,
    DataModel,
    StrictJsonModel,
    UuidStr,
    VersionedFile,
    dumps_line,
    loads_strict,
)


def trial_uuid(session_uuid: str, row: int) -> str:
    """Return the trial's UUID: uuid5 of the session UUID and the row number.

    Derived, so any copy of a row (an export, an ingest record keyed by line
    position) computes the same id without a lookup.
    """
    return str(uuid.uuid5(uuid.UUID(session_uuid), str(row)))


@register
class TrialsHeader(VersionedFile):
    """First line of the trial rows file."""

    model: Literal["msw.trials"] = "msw.trials"
    schema_version: str = "2.0"
    session_uuid: UuidStr
    task: str
    task_version: int | str


class Event(DataModel):
    """A task event: what happened, when, on which clock.

    ``data`` holds the event's own fields (a poke's port; for a setting changed
    during the run, its path, new and previous value).
    """

    name: str
    t: float
    clock: ClockName = "bpod"
    data: dict[str, Any] = Field(default_factory=dict)


class Hardware(DataModel):
    """Raw hardware export per trial. ``bpod`` is Bpod's trial export as given
    (``States timestamps``, ``Events timestamps``, ...), converted with
    ``strict_json``: state tuples become two-element lists, NaN becomes null."""

    bpod: dict[str, Any] | None = None


class Trial(StrictJsonModel):
    """One row of the trial rows file.

    Attributes:
        session_uuid: the session this row belongs to.
        row: 0-based line number among the rows, counting every row.
        trial_index: the task's own trial counter; ``None`` on rows that are not
            task trials (barcode rows).
        trial_uuid: ``trial_uuid(session_uuid, row)``; filled when not given,
            checked when given.
        task_version: the task logic version that wrote the row.
        kind: tags (``task``, ``barcode``, ``free_reward``, ``perturbed:<name>``).
        t: wall time at trial end and the Bpod times.
        params, states, outcome: the task's slots.
        events: task events.
        reward: rewards delivered, one per delivery (per port); empty when none.
        hw: raw hardware export.
        info: a not yet converted task's row dict, verbatim; ``None`` once the
            task fills the slots. A row uses one or the other.
    """

    session_uuid: UuidStr
    row: int = Field(ge=0)
    trial_index: int | None = Field(default=None, ge=0)
    trial_uuid: str
    task_version: int | str
    kind: list[str] = Field(default_factory=lambda: ["task"])
    t: TrialTime
    params: dict[str, Any] = Field(default_factory=dict)
    states: dict[str, Any] = Field(default_factory=dict)
    events: list[Event] = Field(default_factory=list)
    outcome: dict[str, Any] = Field(default_factory=dict)
    reward: list[Reward] = Field(default_factory=list)
    hw: Hardware = Field(default_factory=Hardware)
    info: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def _default_trial_uuid(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("trial_uuid"):
            try:
                return data | {
                    "trial_uuid": trial_uuid(data["session_uuid"], data["row"])
                }
            except (KeyError, TypeError, ValueError):
                return data  # the field validators report what is missing or wrong
        return data

    @model_validator(mode="after")
    def _check_row(self) -> Self:
        expected = trial_uuid(self.session_uuid, self.row)
        if self.trial_uuid != expected:
            raise ValueError(
                f"trial_uuid {self.trial_uuid} does not match session_uuid and row "
                f"{self.row} (expected {expected})"
            )
        if self.info is not None and (self.params or self.states or self.outcome):
            raise ValueError("a row fills either info or params/states/outcome")
        return self

    def to_line(self) -> str:
        """Return the row as one line of strict JSON, without the newline."""
        return dumps_line(self.model_dump(mode="json"))

    @classmethod
    def from_line(cls, line: str) -> Self:
        """Parse one row line (strict JSON: NaN and Infinity refused)."""
        return cls.model_validate(loads_strict(line), context=READ_CONTEXT)


def read_trials_text(
    text: str, row_model: type[Trial] = Trial
) -> tuple[TrialsHeader, list[Trial]]:
    """Parse a whole trial rows file: the header, then one row per line.

    A last line without its newline is a row cut off by a crash and is dropped.

    Raises:
        RegistryError: the first line is not an ``msw.trials`` 2.x header.
        ValueError: rows out of order or from another session.
        pydantic.ValidationError: a row does not match ``row_model``.
    """
    lines = text.split("\n")
    complete = lines[:-1]
    if not complete:
        raise ValueError("trial rows file has no complete header line")
    header = TrialsHeader.from_data(loads_strict(complete[0]))
    rows = [row_model.from_line(line) for line in complete[1:] if line]
    for i, trial in enumerate(rows):
        if trial.row != i or trial.session_uuid != header.session_uuid:
            raise ValueError(
                f"row {i}: expected row {i} of session {header.session_uuid}, "
                f"got row {trial.row} of session {trial.session_uuid}"
            )
    return header, rows


def header_line(header: TrialsHeader) -> str:
    """Return the header as one line of strict JSON, without the newline."""
    return dumps_line(header.to_data())


__all__ = [
    "Event",
    "Hardware",
    "Trial",
    "TrialsHeader",
    "header_line",
    "read_trials_text",
    "trial_uuid",
]
