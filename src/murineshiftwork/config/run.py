"""The resolved run: a self-contained payload that one host resolves and another runs.

A ``ResolvedRun`` holds everything the executing host needs and nothing it has to look
up in the config: the selected entities with referenced files inlined, the settings of
the running task (or procedure), and the subject's state for that task. It also
carries, outside its hash, where each value came from (``provenance``: one
:class:`Source` per leaf, the winner only). The chain of values each one replaced is
not part of it: the resolver returns that beside the run, as a
:class:`~murineshiftwork.config.provenance.Provenance` map.

Three kinds of run resolve into this one model:

- ``session``: a subject runs a task; ``subject`` and ``task`` are set.
- ``procedure``: a maintenance or calibration procedure on a setup, optionally
  with a preset; ``procedure`` is set, and its settings are under
  ``settings.procedures.<name>``.
- ``check``: device checks on a setup; ``checks`` names them (empty: all checks
  for the setup's roles).
Host-specific work (device nodes from ``port_by_path``, secret values, path
expansion) happens after it, on the host that executes the run. The host file is
never read to resolve a run, and secrets appear only by name (``secrets_required``).

**Immutable and unshared.** The model is frozen and its data fields are deep,
read-only copies (:mod:`murineshiftwork.config.frozen`), so a run shares nothing
mutable with the loaded config and cannot change after its hash is taken.

**Versioned and tolerant.** Authored config files refuse unknown keys; the payload
does not, because it travels between hosts that may run different releases. It
declares ``model: msw.resolved_run`` and its ``schema_version`` (``major.minor``,
registered in the model registry), the config schema it was resolved from
(``config_schema_version``, ``config_schema_minor``) and ``features``, the optional
behaviour it depends on. A reader accepts a payload of its own major version, keeps
fields it does not know verbatim, and refuses a payload of another major version or
one that names a feature it does not know. Adding a field or a feature is a minor
change; changing the meaning of one is a major change.

**Hash.** ``payload_sha256`` is the sha256 of the RFC 8785 canonical JSON of the
fields in :data:`HASH_SCOPE`: settings, the entities (``uses``, ``devices``,
``boxes``), the task with its version, the mode, the procedure and its preset, the
checks, ``requires``, the package versions, the level-0 defaults hash and the
claims hash. Everything that describes one resolution rather than
what runs is outside it: ``run_id`` and the request placeholders, ``source``, the
config schema version,
``resolved_by``, ``provenance``; so are the subject, its identity, state and
``state_revision``, an inlined device file's
``file`` (its content and ``content_sha256`` are covered), the
setup and machine names, and the machine's ``os``, ``paths`` and ``services``, which
are host facts the executing host may override at bind; and the ``namespace``,
which decides where the run's files go and which subject names are valid (checked
before the run resolves), not what the run does. Two sessions with the same
hash ran the same config, whatever the file layout, host or time of resolution.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from murineshiftwork.components.registry import register
from murineshiftwork.config.canonical import sha256_hex
from murineshiftwork.config.errors import (
    ConfigError,
    ContentHashError,
    PayloadVersionError,
    SchemaVersionError,
)
from murineshiftwork.config.frozen import FrozenDict, freeze
from murineshiftwork.config.models import SCHEMA_VERSION
from murineshiftwork.config.request import ContainerRef, GroupRef, RunId, RunKind
from murineshiftwork.config.schema import check_supported

Level = Literal[
    "defaults",
    "machine",
    "setup",
    "task",
    "mode",
    "subject",
    "state",
    "procedure",
    "preset",
    "run",
]
"""Config levels, lowest priority first.

A session resolves ``defaults < machine < setup < task < mode < subject < run``; a
procedure ``defaults < machine < setup < procedure < preset < run``; a check
``machine < setup < run``. ``state`` is the machine-written subject state, a branch of
its own beside the settings.
"""

LEVELS: tuple[Level, ...] = get_args(Level)

RESOLVED_RUN_MODEL: Final = "msw.resolved_run"
"""The registry name of the payload model."""

PAYLOAD_VERSION: Final = "1.5"
"""The payload's ``schema_version`` this package writes (``major.minor``)."""

KNOWN_FEATURES: Final[frozenset[str]] = frozenset()
"""Optional payload features this reader understands."""

HASH_SCOPE: Final = (
    "settings",
    "uses",
    "devices",
    "boxes",
    "task",
    "mode",
    "procedure",
    "checks",
    "requires",
    "packages",
    "defaults_sha256",
    "claims_sha256",
    "aliases_sha256",
)
"""Top-level payload fields covered by ``payload_sha256``. ``aliases_sha256`` is
left out when the payload does not carry it or carries ``null`` (a run resolved
without an alias table), so such a payload hashes as it did before payload 1.5."""

FrozenMap = Annotated[dict[str, Any], AfterValidator(freeze)]


INLINED_KEYS: Final = frozenset({"file", "content_sha256", "content"})
"""The keys of an inlined device file reference."""


def hash_view(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return the part of a payload (as JSON data) that ``payload_sha256`` covers.

    An inlined file reference in ``devices`` is covered by its content and
    ``content_sha256``; its ``file`` (where it was read, an absolute path for a
    run's own files) is provenance and left out, so the hash does not depend on
    where the files sit.
    """
    view = {key: payload[key] for key in HASH_SCOPE if key in payload}
    if view.get("aliases_sha256", "") is None:
        del view["aliases_sha256"]
    if "devices" in view:
        view["devices"] = _without_reference_paths(view["devices"])
    return view


def _without_reference_paths(value: Any) -> Any:
    if isinstance(value, Mapping):
        if set(value) == INLINED_KEYS:
            return {k: v for k, v in value.items() if k != "file"}
        return {k: _without_reference_paths(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_reference_paths(v) for v in value]
    return value


class _Wire(BaseModel):
    """A payload model: frozen, keeps unknown fields verbatim and read-only."""

    model_config = ConfigDict(extra="allow", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _freeze_unknown(cls, data: Any) -> Any:
        if isinstance(data, Mapping):
            return {
                k: v if k in cls.model_fields else freeze(v) for k, v in data.items()
            }
        return data


class Source(_Wire):
    """Where one payload value came from: the winner of the merge at that leaf.

    Attributes:
        level: the config level, or ``None`` for a value the resolver made.
        origin: a file label, ``pkg:<dist>==<version>:<name>`` for package
            defaults, ``model:<name>`` for model defaults, ``cli:--set`` or
            ``cli:-f[<n>]:<name>`` for run overrides, ``request`` for the run's
            names and ids; ``None`` for a value the resolver made.
        key: JSON pointer where it was written (in the config document, the
            package defaults or the request).
        line: 1-based line in that file, when known.
        file: the file label when it came from a file (the same as ``origin``
            then); kept for readers of the first payload version.
    """

    level: Level | None = None
    origin: str | None = None
    key: str | None = None
    line: int | None = None
    file: str | None = None


class RunSource(_Wire):
    """Where the config of a run came from.

    Attributes:
        kind: kind of source (``dir``, ``git``, ``db``, ``server``).
        id: stable name of the source; prefixes provenance labels when set.
        revision: revision of the source when it has one; version control is
            never assumed.
        dirty: whether the source had uncommitted changes, when known.
    """

    kind: str = "dir"
    id: str | None = None
    revision: str | None = None
    dirty: bool | None = None


class EntityRef(_Wire):
    """An entity by name, with its generated id when it has one."""

    name: str
    id: str | None = None


class TaskRef(_Wire):
    """The running task and the version of its trial logic (``None`` when unknown)."""

    name: str
    version: int | None = None


class ProcedureRef(_Wire):
    """The procedure a ``procedure`` run performs, and the preset applied."""

    name: str
    preset: str | None = None


class ResolvedMachine(_Wire):
    """The setup's machine, without its entity collections (host facts, unhashed)."""

    name: str
    id: str | None = None
    os: str | None = None
    paths: FrozenMap = Field(default_factory=FrozenDict)
    services: FrozenMap = Field(default_factory=FrozenDict)


class ResolvedNamespace(_Wire):
    """The namespace the run uses, as the config named it and as it was read.

    Attributes:
        ref: the reference that won (setup's over machine's, a later file's over
            an earlier one's): a built-in name or a spec file as written.
        source: ``builtin:<name>``; ``bundle:<name>`` for a spec a bundle carried
            that the resolving host does not ship; or the spec file as recorded
            (relative to the tree root, or an absolute path for one named in an
            ``-f`` file).
        name: the spec's name.
        version: the spec's version.
        sha256: sha256 of the canonical JSON of ``content``.
        content: the spec, so the executing host builds the folders with exactly
            the spec the run was resolved with.
    """

    ref: str
    source: str
    name: str
    version: str
    sha256: str
    content: FrozenMap = Field(default_factory=FrozenDict)


@dataclass(frozen=True)
class Translation:
    """The alias table and map that turn a resolved run into the settings a task
    package reads, as a run records them (:func:`resolve_layered`'s ``translation``).

    The alias table decides which value reaches which task key, so its hash is in
    the payload hash. The map is migration data; what of it reaches a run (a
    relocated package default) is already in ``defaults_sha256``, so its hash is
    recorded but not hashed, and a run from ``-f`` files without a map hashes like
    the tree's.

    Attributes:
        aliases_sha256: sha256 of the canonical JSON of the alias table as parsed
            (comments and layout do not count).
        map_sha256: the same for the map; ``None`` without one.
    """

    aliases_sha256: str
    map_sha256: str | None = None

    @classmethod
    def of(
        cls, aliases: Mapping[str, Any], map_data: Mapping[str, Any] | None = None
    ) -> Translation:
        """The record of an alias table and a map (parsed YAML)."""
        from murineshiftwork.config.merge import to_jsonable

        return cls(
            aliases_sha256=sha256_hex(to_jsonable(aliases)),
            map_sha256=sha256_hex(to_jsonable(map_data)) if map_data else None,
        )


@register
class ResolvedRun(_Wire):
    """One resolved run, ready to be sent to the host that executes it.

    Attributes:
        model: ``msw.resolved_run``.
        schema_version: payload schema version, ``major.minor``.
        features: optional behaviour this payload needs the reader to understand.
        config_schema_version: config schema major version the run was resolved
            from.
        config_schema_minor: the highest config schema minor among the files the
            run was resolved from (``3`` and ``"3.0"`` are minor 0); outside the
            hash. Payload 1.3.
        kind: the kind of run.
        run_id: the request's run id; the session's ``session_uuid``.
        container, parent_run_id, group: the request's placeholders.
        source: where the config came from.
        resolved_by: ``local``, or the name of the server that resolved it.
        machine: the setup's machine (name, id and host facts).
        setup: name and id.
        subject: name and id; a session's only.
        task: name and version of the task's trial logic; a session's only.
        mode: the task mode applied, if any.
        procedure: name and preset; a procedure run's only.
        checks: the checks a check run asks for; empty for all.
        requires: roles the task or procedure requires; all filled in ``uses``.
        uses: role to entity name, as the setup selects them.
        devices: the selected devices, by name; file references inlined as
            ``{"file", "content_sha256", "content"}``.
        boxes: the selected boxes, by name.
        settings: resolved settings; shared keys plain, the running task's keys
            under ``tasks.<task>`` (no other task's block), a procedure's under
            ``procedures.<name>``.
        state: the subject's state for the running task.
        state_revision: sha256 of the canonical JSON of the subject's whole state
            branch as resolved; a later state update compares it to detect that
            the state changed in between.
        identity: the subject's identity.
        namespace: the namespace that names the run's folders and checked its
            subject (:class:`ResolvedNamespace`); outside the hash. Payload 1.4.
        secrets_required: names of the secrets the executing host must supply;
            each appears in the payload as ``{"secret": name}``.
        provenance: JSON pointer of every other payload leaf to its
            :class:`Source`; outside the hash.
        packages: distribution name to version of the packages used to resolve,
            including every plugin whose claimed section the run holds.
        defaults_sha256: hash of the task package's level-0 defaults, if given.
        claims_sha256: hash of the claims the run was validated with (core's and
            the plugins' it used); the executing host compares it with its own,
            like the defaults hash. Payload 1.2.
        aliases_sha256: the alias table the task's settings are translated with
            (:class:`Translation`); inside the hash. Payload 1.5.
        map_sha256: the migration map read with it; outside the hash. Payload 1.5.
        payload_sha256: sha256 of the canonical JSON of :data:`HASH_SCOPE`.
    """

    model: Literal["msw.resolved_run"] = RESOLVED_RUN_MODEL
    schema_version: str = PAYLOAD_VERSION
    features: tuple[str, ...] = ()
    config_schema_version: Literal[3] = SCHEMA_VERSION
    config_schema_minor: int = Field(default=0, ge=0)
    kind: RunKind = "session"
    run_id: RunId
    container: ContainerRef | None = None
    parent_run_id: RunId | None = None
    group: GroupRef | None = None
    source: RunSource = Field(default_factory=RunSource)
    resolved_by: str = "local"
    machine: ResolvedMachine
    setup: EntityRef
    subject: EntityRef | None = None
    task: TaskRef | None = None
    mode: str | None = None
    procedure: ProcedureRef | None = None
    checks: tuple[str, ...] = ()
    requires: tuple[str, ...] = ()
    uses: FrozenMap = Field(default_factory=FrozenDict)
    devices: FrozenMap = Field(default_factory=FrozenDict)
    boxes: FrozenMap = Field(default_factory=FrozenDict)
    settings: FrozenMap = Field(default_factory=FrozenDict)
    state: FrozenMap = Field(default_factory=FrozenDict)
    state_revision: str | None = None
    identity: FrozenMap = Field(default_factory=FrozenDict)
    namespace: ResolvedNamespace | None = None
    secrets_required: tuple[str, ...] = ()
    provenance: Annotated[dict[str, Source], AfterValidator(FrozenDict)] = Field(
        default_factory=FrozenDict
    )
    packages: FrozenMap = Field(default_factory=FrozenDict)
    defaults_sha256: str | None = None
    claims_sha256: str | None = None
    aliases_sha256: str | None = None
    map_sha256: str | None = None
    payload_sha256: str = ""

    @model_validator(mode="after")
    def _kind_fields(self) -> ResolvedRun:
        if self.kind == "session" and (self.subject is None or self.task is None):
            raise ValueError("a session run has a subject and a task")
        if self.kind == "procedure" and self.procedure is None:
            raise ValueError("a procedure run names its procedure")
        return self

    def compute_hash(self) -> str:
        """Return the content hash of this payload."""
        return sha256_hex(hash_view(self.model_dump(mode="json")))

    def with_hash(self) -> ResolvedRun:
        """Return a copy whose ``payload_sha256`` matches its payload."""
        return self.model_copy(update={"payload_sha256": self.compute_hash()})

    def verify(self) -> None:
        """Check that ``payload_sha256`` matches the payload.

        Raises:
            ContentHashError: when it does not.
        """
        _check_hash(self.payload_sha256, self.compute_hash())

    def to_json(self, *, indent: int | None = None) -> str:
        """Return the run as JSON text."""
        return self.model_dump_json(indent=indent)

    @classmethod
    def from_json(cls, text: str | bytes, *, verify: bool = True) -> ResolvedRun:
        """Parse a run from JSON text.

        The version checks run on the raw JSON before the model is built, and the
        hash is checked over the raw JSON as received, so fields this reader does
        not know are covered as the sender hashed them.

        Raises:
            PayloadVersionError: for another model or major ``schema_version``,
                or a feature this reader does not know.
            SchemaVersionError: when the payload is not config schema version 3.
            ContentHashError: when ``verify`` is true and the hash does not match.
            ConfigError: for text that is not one JSON object, or has duplicate
                keys or non-finite numbers.
            pydantic.ValidationError: when the payload does not validate.
        """
        data = _parse_json_object(text)
        check_payload_version(data)
        if verify:
            _check_hash(data.get("payload_sha256"), sha256_hex(hash_view(data)))
        return cls.model_validate(data)


def check_payload_version(data: Mapping[str, Any]) -> None:
    """Check that a payload (as JSON data) can be read by this package.

    Raises:
        PayloadVersionError: for another ``model``, a missing or malformed
            ``schema_version``, another major version, or a feature this reader
            does not know.
        SchemaVersionError: when ``config_schema_version`` is not the integer 3,
            or ``config_schema_minor`` is above the minor this package reads: a
            run resolved from a newer config may hold a value this host would
            misread.
    """
    if data.get("model") != RESOLVED_RUN_MODEL:
        raise PayloadVersionError(
            f"payload model is {data.get('model')!r}, expected {RESOLVED_RUN_MODEL!r}"
        )
    version = data.get("schema_version")
    major = PAYLOAD_VERSION.split(".")[0]
    parts = version.split(".") if isinstance(version, str) else []
    if len(parts) != 2 or not all(p.isdigit() for p in parts):
        raise PayloadVersionError(
            f"payload schema_version must be 'major.minor', found {version!r}"
        )
    if parts[0] != major:
        raise PayloadVersionError(
            f"payload schema_version {version} is not readable here: this reader reads "
            f"major version {major} ({PAYLOAD_VERSION})"
        )
    features = data.get("features", [])
    if not isinstance(features, list) or not all(isinstance(f, str) for f in features):
        raise PayloadVersionError("features must be a list of names")
    unknown = sorted(set(features) - KNOWN_FEATURES)
    if unknown:
        raise PayloadVersionError(
            f"payload needs features this reader does not know: {unknown}"
        )
    schema = data.get("config_schema_version")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        raise SchemaVersionError(
            f"resolved run has config_schema_version {schema!r}, this reader reads "
            f"{SCHEMA_VERSION} only"
        )
    minor = data.get("config_schema_minor", 0)
    if type(minor) is not int or minor < 0:
        raise SchemaVersionError(
            f"resolved run has config_schema_minor {minor!r}, expected a whole number"
        )
    check_supported(minor, "resolved run")


def _check_hash(stated: Any, actual: str) -> None:
    if stated != actual:
        raise ContentHashError(
            f"payload hash mismatch: payload says {stated!r}, content gives {actual!r}"
        )


def _parse_json_object(text: str | bytes) -> dict[str, Any]:
    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                raise ConfigError(f"duplicate key {key!r} in JSON")
            out[key] = value
        return out

    def no_constant(name: str) -> Any:
        raise ConfigError(f"{name} is not a JSON number")

    data = json.loads(text, object_pairs_hook=no_duplicates, parse_constant=no_constant)
    if not isinstance(data, dict):
        raise ConfigError("a resolved run must be a JSON object")
    return data
