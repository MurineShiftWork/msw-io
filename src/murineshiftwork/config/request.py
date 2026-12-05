"""What a caller asks to run: the ``RunRequest``.

One request model covers every kind of run, so sessions, maintenance procedures and
device checks share dispatch, ids and records:

- ``kind``: ``session`` (a subject runs a task), ``procedure`` (flush, calibrate)
  or ``check`` (a device check).
- ``run_id``: a UUID assigned by the requester before dispatch. It is the
  idempotency key (a repeated dispatch with the same id names the same run, never
  a second one) and, for a session, it is the session's ``session_uuid``.
- ``container``, ``parent_run_id`` and ``group`` are placeholders: a run that is
  part of a host session, a run started by another run, and runs dispatched
  together. One run is one subject in one box; nothing reads these yet.

Only ``session`` resolves today; the other kinds are accepted as requests so their
shape is fixed.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from murineshiftwork.config.frozen import freeze
from murineshiftwork.config.models import Settings

RunKind = Literal["session", "procedure", "check"]
"""The kinds of run."""


def _run_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise ValueError(f"run id {value!r} is not a UUID") from exc


RunId = Annotated[str, AfterValidator(_run_id)]
"""A run id: a UUID in its canonical lower-case hyphenated form."""


def new_run_id() -> str:
    """Return a new run id (a random UUID)."""
    return str(uuid.uuid4())


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ContainerRef(_Frozen):
    """Placeholder: the host session or container a run belongs to."""

    id: str
    name: str | None = None
    role: str | None = None


class GroupRef(_Frozen):
    """Placeholder: runs dispatched together, as one of ``size``."""

    id: str
    index: int | None = None
    size: int | None = None


class RunRequest(_Frozen):
    """A request to run something on a setup.

    Attributes:
        kind: what kind of run.
        run_id: idempotency key; the session's ``session_uuid`` for a session.
        setup: the setup that runs it (and so the machine).
        subject: the subject id; required for a session.
        task: the task; required for a session.
        mode: a mode of the task.
        overrides: settings for this run only, the highest level; the same shape
            as any level's settings.
        container: placeholder, see the module docstring.
        parent_run_id: placeholder, see the module docstring.
        group: placeholder, see the module docstring.
    """

    kind: RunKind
    run_id: RunId
    setup: str
    subject: str | None = None
    task: str | None = None
    mode: str | None = None
    overrides: Annotated[Settings, AfterValidator(freeze)] = Field(default_factory=dict)
    container: ContainerRef | None = None
    parent_run_id: RunId | None = None
    group: GroupRef | None = None

    @model_validator(mode="after")
    def _session_fields(self) -> RunRequest:
        if self.kind == "session" and (self.subject is None or self.task is None):
            raise ValueError("a session request needs a subject and a task")
        return self

    @classmethod
    def session(
        cls,
        setup: str,
        subject: str,
        task: str,
        *,
        mode: str | None = None,
        overrides: dict[str, Any] | None = None,
        run_id: str | None = None,
    ) -> RunRequest:
        """Return a session request, with a new ``run_id`` unless one is given."""
        return cls(
            kind="session",
            run_id=run_id or new_run_id(),
            setup=setup,
            subject=subject,
            task=task,
            mode=mode,
            overrides=overrides or {},
        )
