"""What a caller asks to run: the ``RunRequest``.

One request model covers every kind of run, so sessions, maintenance procedures and
device checks share dispatch, ids and records. The same class is the ``request`` of
``run.json``.

- ``kind``: ``session`` (a subject runs a task), ``procedure`` (flush, calibrate,
  with an optional preset) or ``check`` (device checks on a setup).
- ``run_id``: a UUID assigned by the requester before dispatch. It is the
  idempotency key (a repeated dispatch with the same id names the same run, never
  a second one) and, for a session, it is the session's ``session_uuid``.
- ``overrides``: settings for this run only, the highest level (``--set key=value``).
  A value at a lower level (a setup's, a subject's) comes from an ``-f`` file, which
  may hold any owner; a request names no level.
- ``state_basis``: the ``state_revision`` of the subject's state the requester based
  the run on. A resolve whose state in force has another revision refuses the run,
  so a run never starts from state the requester did not see.
- ``sets`` and ``files``: the ``--set`` strings and ``-f`` files as given, recorded so
  that ``run.json`` shows what was typed. They are a record only: the resolver reads
  ``overrides``, and ``-f`` files are already merged into the config it receives.
- ``container``, ``parent_run_id`` and ``group`` are placeholders: a run that is
  part of a host session, a run started by another run, and runs dispatched
  together. One run is one subject in one box; nothing reads these yet.

Settings in a request have the shape of any level's settings: shared keys plain, a
task's keys under ``tasks.<task>``, a procedure's under ``procedures.<name>``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, model_validator

from murineshiftwork.components.base import Component
from murineshiftwork.config.errors import ConfigError, StaleStateError
from murineshiftwork.config.frozen import freeze, thaw
from murineshiftwork.config.models import Settings
from murineshiftwork.config.settings import SettingsEnvelope
from murineshiftwork.config.strict_yaml import load_yaml

RunKind = Literal["session", "procedure", "check"]
"""The kinds of run."""


def _run_id(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as exc:
        raise ValueError(f"run id {value!r} is not a UUID") from exc


RunId = Annotated[str, AfterValidator(_run_id)]
"""A run id: a UUID in its canonical lower-case hyphenated form."""

FrozenSettings = Annotated[Settings, AfterValidator(freeze)]


def new_run_id() -> str:
    """Return a new run id (a random UUID)."""
    return str(uuid.uuid4())


class _Frozen(Component):
    """Frozen; unknown keys refused, or kept when read from a newer minor version
    of a record (``context={KEEP_UNKNOWN: True}``, as the ``run.json`` reader does)."""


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


class FileRef(_Frozen):
    """A file given to the run (``-f``), by path as given and content hash."""

    path: str
    sha256: str


class RunRequest(_Frozen):
    """A request to run something on a setup.

    Attributes:
        kind: what kind of run.
        run_id: idempotency key; the session's ``session_uuid`` for a session.
        setup: the setup that runs it (and so the machine).
        subject: the subject id; a session's only, and required there.
        task: the task; a session's only, and required there.
        mode: a mode of the task.
        procedure: the procedure; a procedure run's only, and required there.
        preset: a preset of the procedure.
        checks: the checks a check run asks for; empty for every check that
            applies to the setup's roles.
        overrides: settings at the run level, the highest.
        state_basis: the subject's ``state_revision`` the requester based the run
            on; a session only. The resolve refuses the run when the state in
            force has another revision.
        sets: the ``--set`` strings as given (record only).
        files: the ``-f`` files as given, with their content hashes (record only).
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
    procedure: str | None = None
    preset: str | None = None
    checks: tuple[str, ...] = ()
    overrides: FrozenSettings = Field(default_factory=dict)
    state_basis: str | None = None
    sets: tuple[str, ...] = ()
    files: tuple[FileRef, ...] = ()
    container: ContainerRef | None = None
    parent_run_id: RunId | None = None
    group: GroupRef | None = None

    @model_validator(mode="after")
    def _kind_fields(self) -> RunRequest:
        session_only = {"subject": self.subject, "task": self.task, "mode": self.mode}
        procedure_only = {"procedure": self.procedure, "preset": self.preset}
        if self.kind == "session":
            if self.subject is None or self.task is None:
                raise ValueError("a session request needs a subject and a task")
            _refuse_set(self.kind, {**procedure_only, "checks": self.checks})
        elif self.kind == "procedure":
            if self.procedure is None:
                raise ValueError("a procedure request needs a procedure")
            _refuse_set(self.kind, {**session_only, "checks": self.checks})
        else:
            _refuse_set(self.kind, {**session_only, **procedure_only})
        if self.kind != "session" and self.state_basis is not None:
            raise ValueError(f"a {self.kind} request has no subject state to base on")
        return self

    @classmethod
    def session(
        cls,
        setup: str,
        subject: str,
        task: str,
        *,
        mode: str | None = None,
        overrides: Mapping[str, Any] | None = None,
        sets: Iterable[str] = (),
        run_id: str | None = None,
        **kw: Any,
    ) -> RunRequest:
        """Return a session request, with a new ``run_id`` unless one is given.

        ``sets`` are ``--set`` strings, applied on top of ``overrides``.
        """
        return cls(
            kind="session",
            run_id=run_id or new_run_id(),
            setup=setup,
            subject=subject,
            task=task,
            mode=mode,
            overrides=overrides or {},
            **kw,
        ).with_sets(sets)

    @classmethod
    def procedure_run(
        cls,
        setup: str,
        procedure: str,
        *,
        preset: str | None = None,
        overrides: Mapping[str, Any] | None = None,
        sets: Iterable[str] = (),
        run_id: str | None = None,
        **kw: Any,
    ) -> RunRequest:
        """Return a procedure request, with a new ``run_id`` unless one is given."""
        return cls(
            kind="procedure",
            run_id=run_id or new_run_id(),
            setup=setup,
            procedure=procedure,
            preset=preset,
            overrides=overrides or {},
            **kw,
        ).with_sets(sets)

    @classmethod
    def check_run(
        cls,
        setup: str,
        checks: Iterable[str] = (),
        *,
        overrides: Mapping[str, Any] | None = None,
        sets: Iterable[str] = (),
        run_id: str | None = None,
        **kw: Any,
    ) -> RunRequest:
        """Return a check request, with a new ``run_id`` unless one is given."""
        return cls(
            kind="check",
            run_id=run_id or new_run_id(),
            setup=setup,
            checks=tuple(checks),
            overrides=overrides or {},
            **kw,
        ).with_sets(sets)

    def with_sets(self, sets: Iterable[str]) -> RunRequest:
        """Return a copy with ``--set`` strings applied and recorded in ``sets``.

        Each string is ``dotted.key=value`` (:func:`parse_set`), the key a
        settings path (``barcode.bit_duration_s``); a key whose first part is not a
        settings key belongs to the run's task or procedure (``reward.amount`` is
        ``tasks.<task>.reward.amount``). Later strings win over earlier ones and
        over ``overrides``.

        Raises:
            ConfigError: for a malformed string, or one naming a level.
            pydantic.ValidationError: for settings that break the settings rules.
        """
        sets = tuple(sets)
        if not sets:
            return self
        run_level = thaw(self.overrides)
        for text in sets:
            path, value = parse_set(text)
            _put(run_level, self._settings_path(path), value)
        data = thaw(self.model_dump())
        data.update(overrides=run_level, sets=self.sets + sets)
        return type(self).model_validate(data)

    def check_state_basis(self, revision: str) -> None:
        """Refuse the run when the requester based it on another state revision.

        Raises:
            StaleStateError: ``state_basis`` is set and is not ``revision``, the
                revision of the subject's state in force.
        """
        if self.state_basis is not None and self.state_basis != revision:
            raise StaleStateError(
                f"subject {self.subject!r}: the request is based on state revision "
                f"{self.state_basis[:12]}, the state in force is {revision[:12]}; "
                "fetch the current state and submit the run again"
            )

    def _settings_path(self, path: tuple[str, ...]) -> tuple[str, ...]:
        """The settings path of a ``--set`` key: a key that is not a settings key
        (``reward.amount``) is the run's task's (``tasks.<task>.reward.amount``) or
        procedure's own key, as in a task's settings block."""
        if path[0] in SettingsEnvelope.model_fields:
            return path
        if self.task is not None:
            return ("tasks", self.task, *path)
        if self.procedure is not None:
            return ("procedures", self.procedure, *path)
        return path


def parse_set(text: str) -> tuple[tuple[str, ...], Any]:
    """Parse one ``--set`` string into ``(key path, value)``.

    The form is ``dotted.key=value``, a value at the run level. The value is read as
    one strict YAML scalar or flow collection (``0.1``, ``true``, ``[1, 3]``,
    ``{a: 1}``); an empty value is ``null``; quote it to keep a string.

    Raises:
        ConfigError: when there is no ``=``, the key is empty or has an empty
            part, the key names a level (``setup:key``: an ``-f`` file sets a
            value at any owner instead), or the value is not strict YAML.
    """
    key, sep, raw = text.partition("=")
    if not sep:
        raise ConfigError(f"--set {text!r}: expected key=value")
    if ":" in key:
        level = key.partition(":")[0]
        raise ConfigError(
            f"--set {text!r}: a set names no level ({level!r}); it is a value of "
            "this run, and an -f file sets a value at any owner"
        )
    path = tuple(key.split("."))
    if not key or not all(path):
        raise ConfigError(f"--set {text!r}: key {key!r} has an empty part")
    value = load_yaml(raw, f"--set {key}")
    return path, value


def _put(target: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    for key in path[:-1]:
        nxt = target.get(key)
        if not isinstance(nxt, dict):
            nxt = target[key] = {}
        target = nxt
    target[path[-1]] = value


def _refuse_set(kind: str, fields: Mapping[str, Any]) -> None:
    given = sorted(k for k, v in fields.items() if v not in (None, ()))
    if given:
        raise ValueError(f"a {kind} request does not take {given}")
