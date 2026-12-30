"""The session file (``<base>.msw.session.yaml``, model ``msw.session`` 3.0).

The session YAML holds who, what and when, the pointers to the run record files with
their hashes, and how each clock maps to wall time. It is written twice: once at
start (``status: running``, no ``ended_at``) and once at end, replacing the start
version. Tasks never rewrite it.

What was asked lives in ``run.json``, what bind derived in ``bound.json``, trials in
the trial rows file and state changes in ``state.jsonl``; the session YAML repeats
none of them. ``msw_format_version: 3`` stays next to the declaration so that readers
of the v2 era, which compare that integer, see a format they do not read the
settings of, instead of a v2 file with its settings missing.
"""

from __future__ import annotations

from typing import Any, Literal, Self

import yaml
from pydantic import AwareDatetime, Field, model_validator

from murineshiftwork.components import Clocks, RewardLine, Status, register
from murineshiftwork.session_model.base import (
    DataModel,
    UuidStr,
    VersionedFile,
)
from murineshiftwork.session_model.state import StateApply


class SessionIdentity(DataModel):
    """Who, what, where and when.

    Attributes:
        session_uuid: the behaviour acquisition's id; equals the run's ``run_id``.
        basename: the acquisition basename the files are named after.
        subject: the subject key (its namespace tag).
        machine, setup, box: where it ran; ``box`` is the box the setup used.
        task, task_version, mode: what ran; ``task_version`` is the task logic
            version that the rows' meaning depends on.
        started_at: wall time at session start, with its zone.
    """

    session_uuid: UuidStr
    basename: str
    subject: str
    machine: str
    setup: str
    box: str | None = None
    task: str
    task_version: int | str
    mode: str | None = None
    started_at: AwareDatetime


class Software(DataModel):
    """What code ran on the executing host: distribution name to version."""

    packages: dict[str, str] = Field(default_factory=dict)
    task_package: str | None = None


class ConfigRef(DataModel):
    """Which config the session ran: hashes of ``run.json`` and ``bound.json``.

    ``payload_sha256`` is the resolved run's content hash (over its canonical JSON,
    not the file bytes). ``source`` says where the config came from; no version
    control is assumed.
    """

    schema_version: int = 3
    schema_minor: int = Field(default=0, ge=0)
    """The config schema minor the run was resolved from (``3.<minor>``); since
    session 3.1."""
    payload_version: str | None = None
    payload_sha256: str
    bound_sha256: str | None = None
    source: dict[str, Any] = Field(default_factory=dict)
    resolved_by: str = "local"
    run_id: UuidStr


class Counts(DataModel):
    """Rows written: every row, and the task's trials among them (no barcode rows)."""

    rows: int = Field(ge=0)
    trials: int = Field(ge=0)


SESSION_FILES = ("run", "bound", "state", "trials", "log")
"""Roles in ``Session.files``; other roles may be added."""


@register
class Session(VersionedFile):
    """The session envelope, written at start and at end.

    Attributes:
        status: ``running`` in the start version; the final status at end.
        files: role to file name (in the acquisition folder) for ``run``,
            ``bound``, ``state``, ``trials`` and ``log``.
        clocks: clock name (``bpod``) to its mapping to wall time.
        reward: port number to what its line delivers (modality, substance).
        host: the executing host's facts (hostname, platform, user).
        host_session: the host session this acquisition belongs to (ephys).
        state_apply: in the end version, what applying the run's state
            updates did: the updates applied and the conflicts met.
        summary: the task's end-of-session slot, typed per task later.
        metadata: free-form operator metadata (``-m KEY=VALUE``).
    """

    model: Literal["msw.session"] = "msw.session"
    schema_version: str = "3.1"
    msw_format_version: Literal[3] = 3
    status: Status = "running"
    identity: SessionIdentity
    software: Software = Field(default_factory=Software)
    config: ConfigRef
    files: dict[str, str] = Field(default_factory=dict)
    clocks: Clocks = Field(default_factory=lambda: Clocks({}))
    reward: dict[str, RewardLine] = Field(default_factory=dict)
    host: dict[str, Any] = Field(default_factory=dict)
    host_session: dict[str, Any] | None = None
    ended_at: AwareDatetime | None = None
    stop_reason: str | None = None
    counts: Counts | None = None
    state_apply: StateApply | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_session(self) -> Self:
        if self.config.run_id != self.identity.session_uuid:
            raise ValueError(
                "config.run_id must equal identity.session_uuid for a session run"
            )
        if (self.status == "running") != (self.ended_at is None):
            raise ValueError("ended_at is set exactly when status is not 'running'")
        return self

    def to_yaml(self) -> str:
        """Return the session as YAML text, keys in model order."""
        return yaml.safe_dump(
            self.to_data(), sort_keys=False, allow_unicode=True, width=100
        )

    @classmethod
    def from_yaml(cls, text: str) -> Session:
        """Parse a session YAML.

        Raises:
            RegistryError: not ``msw.session`` 3.x (a v2 session has no
                declaration and goes to the v2 era reader).
            pydantic.ValidationError: the file does not match the model.
        """
        return cls.from_data(yaml.safe_load(text))
