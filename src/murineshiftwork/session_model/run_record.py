"""The run record files: ``<base>.msw.run.json`` and ``<base>.msw.bound.json``.

``run.json`` (model ``msw.run``) is what was asked: the run request as the requester
sent it and the resolved run verbatim, so an ad hoc ``--set`` is visible as such and
the payload can be checked against its hash. The resolved run carries where each of
its values came from (outside its hash); what each value replaced is not stored, it
is recomputed from the config when asked, except for the essential parameters a
later level overrode (``overrides``), which a reader of the record must see. ``bound.json`` (model ``msw.bound_run``)
is what the executing host derived when it bound the run: device nodes, expanded
paths, service endpoints, valve open times, its own package versions. It names the
secrets it used and where each came from, never their values.

``run.json`` also holds the run's prechecks (``prechecks``): what the host checked
before the session started (each device port, service, camera agent, the data
dir), with the result and the time each took. They describe this host at start,
not the run asked for, so they are outside the payload hash like every other
field beside ``resolved``.

The session YAML holds the resolved run's ``payload_sha256`` and ``bound.json``'s
``sha256()``, so a reader can tell that the files belong to the session unchanged.
"""

from __future__ import annotations

import hashlib
from typing import Any, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from murineshiftwork.components import Component, register
from murineshiftwork.config import (
    Override,
    ResolvedRun,
    RunRequest,
    canonical_json,
)
from murineshiftwork.session_model.base import (
    UuidStr,
    VersionedFile,
    loads_strict,
)

PrecheckResult = Literal["ok", "warn", "fail", "simulated", "skip"]
"""``ok``; ``warn`` an optional check that failed; ``fail`` a required check that
failed (the run is refused); ``simulated`` not checked, the run is simulated;
``skip`` not applicable on this host."""


class Precheck(Component):
    """One check of a run's prechecks: a device or service, and what was checked."""

    device: str
    """What was checked: a device role (``bpod``), a camera group or agent, a
    service (``openephys``), ``data dir``, a secret."""
    check: str
    """How: ``serial open``, ``agent status``, ``free space`` ..."""
    result: PrecheckResult
    required: bool
    """Whether a failure refuses the run; an optional one only warns."""
    seconds: float = Field(ge=0)
    detail: str = ""


class Prechecks(Component):
    """The checks a host ran, in parallel, before the run's session started."""

    checked_at: AwareDatetime
    simulated: bool
    ok: bool
    """No required check failed."""
    checks: list[Precheck] = Field(default_factory=list)


@register
class RunRecord(VersionedFile):
    """``run.json``: the request and the resolved run, verbatim."""

    model: Literal["msw.run"] = "msw.run"
    schema_version: str = "1.3"
    request: RunRequest
    resolved: ResolvedRun
    overrides: list[Override] = Field(default_factory=list)
    """Essential parameters whose value replaced one written in a config file or on
    the command line (``Resolution.overrides``); since 1.1."""
    state_write: Literal["tree", "return"] | None = None
    """Where the run's state updates go: ``tree`` (the config tree's ``state/``,
    under its lock) or ``return`` (nothing on disk; the run's result carries the
    updated state document and its revision). ``None`` for a run with no subject
    state (a procedure, a check); since 1.1."""
    state_write_from: str | None = None
    """What chose ``state_write``: ``default`` (``tree`` with a config tree, else
    ``return``), ``host policy`` (the host file's ``policy.state_write``),
    ``--state-to``, or ``request`` (a run started by a request always returns its
    state); since 1.2."""
    prechecks: Prechecks | None = None
    """What the host checked before the session started (:class:`Prechecks`);
    ``None`` for a run started without them. Outside the payload hash; since 1.3."""

    @model_validator(mode="after")
    def _same_run(self) -> Self:
        if self.resolved.run_id != self.request.run_id:
            raise ValueError(
                f"request run_id {self.request.run_id} differs from the resolved "
                f"run's {self.resolved.run_id}"
            )
        return self

    @property
    def payload_sha256(self) -> str:
        """The resolved run's content hash (the session YAML's ``payload_sha256``)."""
        return self.resolved.payload_sha256

    def to_json(self, *, indent: int | None = 2) -> str:
        """Return ``run.json`` text."""
        return self.model_dump_json(indent=indent)

    @classmethod
    def from_json(cls, text: str | bytes, *, verify: bool = True) -> RunRecord:
        """Parse ``run.json``, by default checking the resolved run's content hash.

        Raises:
            RegistryError: not ``msw.run`` 1.x.
            ContentHashError: ``verify`` is true and the payload hash does not match.
            pydantic.ValidationError: the file does not match the model.
        """
        record = cls.from_data(loads_strict(text))
        if verify:
            record.resolved.verify()
        return record


@register
class BoundRecord(VersionedFile):
    """``bound.json``: what bind derived for one run on the executing host.

    Attributes:
        run_id: the run bound.
        payload_sha256: hash of the resolved run that was bound.
        bound_at: wall time of binding, with its zone.
        host: the executing host's facts (hostname, platform, user).
        packages: distribution name to version on the executing host.
        device_nodes: device name to the node bind found (from ``port_by_path``).
        paths: path name to its expanded value on this host.
        services: service name to the endpoint used; a camera agent as
            ``camera_agents.<agent>``.
        endpoints: each host key that supplied an endpoint
            (``services.<service>.url``, ``services.camera_agents.<agent>.url``)
            to where it came from: ``host file`` or ``cli:--host-set``. Added in
            1.1.
        secrets: secret name to the kind of definition that supplied it
            (``file``, ``env``); never the value.
        valves: valve name to what dosing used: the calibration's pointer into
            the payload and its hash, the fit, the open time per amount.
        settings_patch: overrides a hook recorded at bind instead of editing the
            hashed settings.
    """

    model: Literal["msw.bound_run"] = "msw.bound_run"
    schema_version: str = "1.1"
    run_id: UuidStr
    payload_sha256: str
    bound_at: AwareDatetime
    host: dict[str, Any] = Field(default_factory=dict)
    packages: dict[str, str] = Field(default_factory=dict)
    device_nodes: dict[str, str] = Field(default_factory=dict)
    paths: dict[str, str] = Field(default_factory=dict)
    services: dict[str, str] = Field(default_factory=dict)
    endpoints: dict[str, str] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)
    valves: dict[str, dict[str, Any]] = Field(default_factory=dict)
    settings_patch: list[dict[str, Any]] = Field(default_factory=list)

    def sha256(self) -> str:
        """sha256 of the record's canonical JSON (the session YAML's ``bound_sha256``)."""
        text = canonical_json(self.to_data())
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def to_json(self, *, indent: int | None = 2) -> str:
        """Return ``bound.json`` text."""
        return self.model_dump_json(indent=indent)

    @classmethod
    def from_json(cls, text: str | bytes) -> BoundRecord:
        """Parse ``bound.json``.

        Raises:
            RegistryError: not ``msw.bound_run`` 1.x.
            pydantic.ValidationError: the file does not match the model.
        """
        return cls.from_data(loads_strict(text))
