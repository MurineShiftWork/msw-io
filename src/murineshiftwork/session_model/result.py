"""The result of one run (model ``msw.run_result`` 1.0).

Every kind of run (session, procedure, check) ends with a ``RunResult``, whether it ran
in this process or on another host behind a server: the same envelope comes back
either way, so a caller never branches on where the run happened.

- ``status`` is one of the shared statuses (:mod:`murineshiftwork.components.status`),
  never ``running``: a result exists only once the run is over. ``ok`` is derived
  from it (a run that ended with usable data) and checked, never set on its own.
- ``warnings`` and ``errors`` are :class:`RunMessage` records with a stable ``code``,
  so a caller can act on a kind of message without parsing its text. State
  conflicts are warnings with code :data:`STATE_CONFLICT`.
- ``outputs`` maps a role (``session``, ``run``, ``bound``, ``state``, ``trials``,
  ``log``) to where that output was written: a path for the files connector, a URL
  or a record id for another.
- ``state_updates`` are the run's updates in order; ``state_apply`` is what applying
  them to the config store did, when that has happened. A run whose state is not
  written on disk (``state_write: return``) carries the updated state document and
  its revision in ``returned_state`` (since 1.1).
"""

from __future__ import annotations

from typing import Any, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from murineshiftwork.components import ENDED_OK, Status, register
from murineshiftwork.session_model.base import (
    DataModel,
    UuidStr,
    VersionedFile,
    loads_strict,
)
from murineshiftwork.session_model.state import ReturnedState, StateApply, StateUpdate

STATE_CONFLICT = "state_conflict"
"""Warning code of a state conflict; ``data`` holds the conflict."""


class RunMessage(DataModel):
    """A warning or an error: a stable ``code``, a human message, structured data."""

    code: str
    message: str
    data: dict[str, Any] = Field(default_factory=dict)


@register
class RunResult(VersionedFile):
    """What a run returns.

    Attributes:
        run_id: the run's id (a session's ``session_uuid``).
        kind: ``session``, ``procedure`` or ``check``.
        status: how it ended; never ``running``.
        ok: whether it ended with usable data (``status`` in ``ENDED_OK``).
        exit_code: the process exit code a command line returns for it.
        started_at, ended_at: wall times with their zone, when known.
        warnings, errors: :class:`RunMessage` records.
        outputs: role to where that output was written.
        state_updates: the run's state updates, in ``seq`` order.
        state_apply: what applying them did, once applied.
        returned_state: the updated state document and its revision, when the
            run returns its state instead of writing it.
        data: kind-specific results (check results, procedure measurements).
    """

    model: Literal["msw.run_result"] = "msw.run_result"
    schema_version: str = "1.1"
    run_id: UuidStr
    kind: Literal["session", "procedure", "check"]
    status: Status
    ok: bool
    exit_code: int = 0
    started_at: AwareDatetime | None = None
    ended_at: AwareDatetime | None = None
    warnings: list[RunMessage] = Field(default_factory=list)
    errors: list[RunMessage] = Field(default_factory=list)
    outputs: dict[str, str] = Field(default_factory=dict)
    state_updates: list[StateUpdate] = Field(default_factory=list)
    state_apply: StateApply | None = None
    returned_state: ReturnedState | None = None
    data: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _derive_ok(cls, data: Any) -> Any:
        if isinstance(data, dict) and "ok" not in data and "status" in data:
            return {**data, "ok": data["status"] in ENDED_OK}
        return data

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.status == "running":
            raise ValueError("a run result is for a run that is over, not 'running'")
        if self.ok != (self.status in ENDED_OK):
            raise ValueError(f"ok={self.ok} does not match status {self.status!r}")
        for update in self.state_updates:
            if update.run_id != self.run_id:
                raise ValueError(
                    f"state update seq {update.seq} belongs to run {update.run_id}"
                )
        return self

    def with_state_apply(self, applied: StateApply) -> RunResult:
        """Return a copy with ``state_apply`` set and a warning per conflict."""
        return self.model_copy(
            update={
                "state_apply": applied,
                "warnings": [*self.warnings, *state_conflict_warnings(applied)],
            }
        )

    def to_json(self, *, indent: int | None = None) -> str:
        """Return the result as JSON text."""
        return self.model_dump_json(indent=indent)

    @classmethod
    def from_json(cls, text: str | bytes) -> RunResult:
        """Parse a result, keeping fields of a newer minor version.

        Raises:
            RegistryError: not ``msw.run_result`` 1.x.
            pydantic.ValidationError: the result does not match the model.
        """
        return cls.from_data(loads_strict(text))


def state_conflict_warnings(applied: StateApply) -> list[RunMessage]:
    """Return one :data:`STATE_CONFLICT` warning per conflict of ``applied``."""
    out = []
    for conflict in applied.conflicts:
        target = f"{conflict.target.kind} {conflict.target.name}"
        out.append(
            RunMessage(
                code=STATE_CONFLICT,
                message=(
                    f"{target} {conflict.path}: kept the value of run "
                    f"{conflict.kept_run}, dropped run {conflict.dropped_run}'s"
                ),
                data=conflict.model_dump(mode="json"),
            )
        )
    return out
