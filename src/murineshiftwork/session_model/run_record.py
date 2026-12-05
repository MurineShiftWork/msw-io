"""The run record files: ``<base>.msw.run.json`` and ``<base>.msw.bound.json``.

``run.json`` (model ``msw.run``) is what was asked: the run request as the requester
sent it and the resolved run verbatim, so an ad hoc ``--set`` is visible as such and
the payload can be checked against its hash. ``bound.json`` (model ``msw.bound_run``)
is what the executing host derived when it bound the run: device nodes, expanded
paths, service endpoints, valve open times, its own package versions. It names the
secrets it used and where each came from, never their values.

The session YAML holds the resolved run's ``payload_sha256`` and ``bound.json``'s
``sha256()``, so a reader can tell that the files belong to the session unchanged.
"""

from __future__ import annotations

import hashlib
from typing import Any, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from murineshiftwork.config import ResolvedRun, canonical_json
from murineshiftwork.session_model._standins import SCHEMA_VERSIONS
from murineshiftwork.session_model.base import (
    DataModel,
    UuidStr,
    VersionedFile,
    loads_strict,
)


class FileRef(DataModel):
    """A file given to the run (``-f``), by path as given and content hash."""

    path: str
    sha256: str


class RunRequest(DataModel):
    """What the requester asked for. Placeholder until the config package has its
    own ``RunRequest``; then this class is replaced by an import of that one.

    Attributes:
        kind: ``session``, ``procedure`` or ``check``.
        run_id: the run's id, made by the requester; the idempotency key.
        sets: ``--set`` values as given (``[level:]key=value``).
        files: ``-f`` files with their content hashes.
        container, parent_run_id, group: placeholders; one run is one subject
            in one box.
    """

    kind: Literal["session", "procedure", "check"] = "session"
    run_id: UuidStr
    setup: str
    subject: str | None = None
    task: str | None = None
    mode: str | None = None
    sets: list[str] = Field(default_factory=list)
    files: list[FileRef] = Field(default_factory=list)
    container: str | None = None
    parent_run_id: str | None = None
    group: dict[str, Any] | None = None


class RunRecord(VersionedFile):
    """``run.json``: the request and the resolved run, verbatim."""

    MODEL = "msw.run"

    model: Literal["msw.run"] = "msw.run"
    schema_version: str = SCHEMA_VERSIONS["msw.run"]
    request: RunRequest
    resolved: ResolvedRun

    @model_validator(mode="after")
    def _same_run(self) -> Self:
        if self.resolved.run_id not in (None, self.request.run_id):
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
            SchemaVersionError: not ``msw.run`` 1.x.
            ContentHashError: ``verify`` is true and the payload hash does not match.
            pydantic.ValidationError: the file does not match the model.
        """
        record = cls.from_data(loads_strict(text))
        if verify:
            record.resolved.verify()
        return record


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
        services: service name to the endpoint used.
        secrets: secret name to the kind of definition that supplied it
            (``file``, ``env``); never the value.
        valves: valve name to what dosing used: the calibration's pointer into
            the payload and its hash, the fit, the open time per amount.
        settings_patch: overrides a hook recorded at bind instead of editing the
            hashed settings.
    """

    MODEL = "msw.bound_run"

    model: Literal["msw.bound_run"] = "msw.bound_run"
    schema_version: str = SCHEMA_VERSIONS["msw.bound_run"]
    run_id: UuidStr
    payload_sha256: str
    bound_at: AwareDatetime
    host: dict[str, Any] = Field(default_factory=dict)
    packages: dict[str, str] = Field(default_factory=dict)
    device_nodes: dict[str, str] = Field(default_factory=dict)
    paths: dict[str, str] = Field(default_factory=dict)
    services: dict[str, str] = Field(default_factory=dict)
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
            SchemaVersionError: not ``msw.bound_run`` 1.x.
            pydantic.ValidationError: the file does not match the model.
        """
        return cls.from_data(loads_strict(text))
