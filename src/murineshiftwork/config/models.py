"""Config document models (schema version 3).

A document has five sections, each a collection keyed by name:

- ``machines``: the entities plugged into one host (``devices``, and ``boxes`` as
  attached devices with ports, valves and their calibrations), plus ``os``,
  ``paths``, ``services`` and machine-level ``settings``. Secret definitions are
  not part of the config: they live in the host file only, and the config names a
  secret with ``{secret: <name>}`` (not under ``services``: a service block declares
  the service and its options; its ``url`` and ``token`` are host facts, refused in
  the config).
- ``setups``: the machine a setup belongs to and the entity it uses for each role.
- ``tasks``: the task's code ``version``, the roles it requires, site settings and
  named ``modes``.
- ``procedures``: maintenance and calibration procedures (flush, calibrate): the
  roles each requires, its settings and named ``presets``.
- ``subjects``: identity, settings, and ``state`` (machine-written), keyed by the
  subject id.

Authored files are strict: unknown keys are refused everywhere except in a subject's
identity, so a typo fails instead of being ignored. Each device type has its own
model; a camera group's backend ``settings`` and a machine's ``services`` are opaque
here and validated by the installed claimant (:mod:`murineshiftwork.config.claims`). Settings follow one envelope at
every level (:mod:`murineshiftwork.config.settings`): core keys typed, task keys under
``tasks.<task>``, procedure keys under ``procedures.<name>``, and each key settable
only at the levels the envelope allows.

Device types and roles are closed sets: each role a setup fills accepts only certain
device types (:data:`ROLE_DEVICE_TYPES`), and the ``box`` role takes a box.

Entities and subjects carry an optional generated ``id`` (see
:mod:`murineshiftwork.config.ids`); ids are unique across the document.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Final, Literal, get_args

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveInt,
    field_validator,
    model_validator,
)

from murineshiftwork.components import RewardLine, ValveCalibration
from murineshiftwork.config.canonical import sha256_hex
from murineshiftwork.config.ids import EntityKind, check_entity_id, check_subject_key
from murineshiftwork.config.settings import check_envelope, level_problems

SCHEMA_VERSION: Final = 3
"""The config schema version this package reads and writes."""

SECTIONS = ("machines", "setups", "tasks", "procedures", "subjects")
"""Top-level document sections, in the order a config tree is loaded."""

SCOPED_KEYS: Final = ("tasks", "procedures")
"""Settings keys that hold one block per task or procedure, kept only for the one
that runs."""

DeviceType = Literal["bpod", "pulsepal", "stage_tower", "scale", "sound", "cameras"]
"""The device types a machine can hold."""

DEVICE_TYPES: Final[tuple[str, ...]] = get_args(DeviceType)

Role = Literal["bpod", "pulsepal", "stage", "scale", "sound", "cameras", "box"]
"""The roles a setup fills and a task requires."""

ROLES: Final[tuple[str, ...]] = get_args(Role)

BOX_ROLE: Final = "box"
"""The role filled by one of the machine's boxes; every other role takes a device."""

ROLE_DEVICE_TYPES: Final[Mapping[str, frozenset[str]]] = {
    "bpod": frozenset({"bpod"}),
    "pulsepal": frozenset({"pulsepal"}),
    "stage": frozenset({"stage_tower"}),
    "scale": frozenset({"scale"}),
    "sound": frozenset({"sound"}),
    "cameras": frozenset({"cameras"}),
}
"""The device types each device role accepts."""


def _check_settings(value: dict[str, Any]) -> dict[str, Any]:
    check_envelope(value)
    for key in SCOPED_KEYS:
        blocks = value.get(key)
        if blocks is None:
            continue
        if not isinstance(blocks, dict) or not all(
            isinstance(v, dict) for v in blocks.values()
        ):
            raise ValueError(f"settings.{key} must map names to mappings")
    return value


Settings = Annotated[dict[str, Any], AfterValidator(_check_settings)]
"""One level's settings, checked against the envelope
(:class:`~murineshiftwork.config.settings.SettingsEnvelope`) and kept as given: core
keys typed, task keys under ``tasks.<task>``, procedure keys under
``procedures.<name>``."""


def _iso_timestamp(value: str) -> str:
    try:
        if "T" in value or " " in value:
            datetime.fromisoformat(value)
        else:
            date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{value!r} is not an ISO 8601 date or date-time") from exc
    return value


IsoTimestamp = Annotated[str, AfterValidator(_iso_timestamp)]
"""An ISO 8601 date or date-time, kept as written (dates stay dates)."""

_PLAIN_INT = re.compile(r"^[1-9][0-9]*$")


def _port_number(value: Any) -> Any:
    if isinstance(value, str) and not _PLAIN_INT.match(value):
        raise ValueError(f"port number {value!r} must be a plain positive integer")
    return value


PortNumber = Annotated[PositiveInt, BeforeValidator(_port_number)]
"""A box port or valve number: a positive integer written without leading zeros."""


def _id_field(kind: EntityKind) -> Any:
    return AfterValidator(lambda v: check_entity_id(v, kind))


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _DeviceBase(_Strict):
    """Fields every device has."""

    id: Annotated[str, _id_field("device")] | None = None


class _SerialDevice(_DeviceBase):
    """A device on a serial port: exactly one of ``port``, which names the device
    directly (``COM1``), or ``port_by_path``, a stable bus path (Linux
    ``/dev/serial/by-path``) that the executing host turns into a device node."""

    port: str | None = None
    port_by_path: str | None = None

    @model_validator(mode="after")
    def _one_port(self) -> _SerialDevice:
        if (self.port is None) == (self.port_by_path is None):
            raise ValueError("set exactly one of port or port_by_path")
        return self


class Bpod(_SerialDevice):
    """A Bpod state machine."""

    type: Literal["bpod"]


class PulsePal(_SerialDevice):
    """A PulsePal stimulator; which outputs a box wires is a box fact."""

    type: Literal["pulsepal"]


class StageAxis(_Strict):
    """One motor axis of a stage tower."""

    id: int
    operating_mode: str | None = None
    position_min: int | None = None
    position_max: int | None = None
    velocity_max: int | None = None


class StageTower(_SerialDevice):
    """A motorised stage: its axes and named positions (axis to raw position)."""

    type: Literal["stage_tower"]
    axes: dict[str, StageAxis] = Field(default_factory=dict)
    known_positions: dict[str, dict[str, dict[str, int]]] = Field(default_factory=dict)


class Scale(_SerialDevice):
    """A scale; ``scale_type`` selects the driver."""

    type: Literal["scale"]
    scale_type: str | None = None


class Sound(_DeviceBase):
    """A sound card, named as the host's audio system knows it."""

    type: Literal["sound"]
    device: str | None = None
    calibration: dict[str, Any] | None = None


class CameraUnit(_Strict):
    """One camera of a group; ``name`` is unique across every group of a device."""

    name: str
    hw_id: str | None = None
    index: NonNegativeInt | None = None


class CameraGroup(_Strict):
    """Cameras recorded by one backend.

    ``settings`` belong to the backend: its claim on
    ``devices.*[type=cameras].groups.*[backend=<name>].settings`` validates them
    and names their file fields. ``record: always`` starts the group in every run,
    ``with_video`` only when the run records video.
    """

    name: str
    backend: str
    role: str | None = None
    record: Literal["with_video", "always"] = "with_video"
    units: list[CameraUnit] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)


class Cameras(_DeviceBase):
    """The camera groups a setup records, one per backend."""

    type: Literal["cameras"]
    groups: list[CameraGroup] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_names(self) -> Cameras:
        for what, names in (
            ("group", [g.name for g in self.groups]),
            ("camera", [u.name for g in self.groups for u in g.units]),
        ):
            twice = sorted({n for n in names if names.count(n) > 1})
            if twice:
                raise ValueError(f"{what} names used twice: {twice}")
        return self


Device = Annotated[
    Bpod | PulsePal | StageTower | Scale | Sound | Cameras,
    Field(discriminator="type"),
]
"""A device on a machine, typed by its ``type``; every field is closed."""


class Valve(_Strict):
    """One valve of a box; without a calibration it cannot deliver a set volume."""

    calibration: ValveCalibration | None = None


CALIBRATION_CLOCK_SKEW: Final = timedelta(minutes=5)
"""How far ahead of the load time a calibration's ``measured_at`` may be (clock skew
between the host that measured it and the one that loads it)."""

LIQUID: Final = "liquid"
"""The reward modality delivered through a valve, which must then be calibrated."""


class Port(_Strict):
    """One port of a box; ``reward`` is the line it delivers, when it delivers one."""

    reward: RewardLine | None = None


class Box(_Strict):
    """A box attached to a machine: ports, valves with calibrations, wiring."""

    id: Annotated[str, _id_field("box")] | None = None
    ports: dict[PortNumber, Port] = Field(default_factory=dict)
    valves: dict[PortNumber, Valve] = Field(default_factory=dict)
    lick_sensors: dict[str, str] = Field(default_factory=dict)
    bnc: dict[PortNumber, str] = Field(default_factory=dict)
    pulsepal: dict[PortNumber, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _calibrations_not_from_the_future(self) -> Box:
        limit = datetime.now(UTC) + CALIBRATION_CLOCK_SKEW
        for number, valve in sorted(self.valves.items()):
            cal = valve.calibration
            if cal is not None and cal.measured_at > limit:
                raise ValueError(
                    f"valves.{number}.calibration.measured_at "
                    f"{cal.measured_at.isoformat()} is in the future (more than "
                    f"{int(CALIBRATION_CLOCK_SKEW.total_seconds() // 60)} minutes "
                    "ahead of now); check the date and time zone it was entered with"
                )
        return self

    def substance_mismatches(self) -> list[tuple[int, str, str]]:
        """Return the liquid-reward ports whose substance differs from their valve's
        calibration, as ``(port, port substance, calibration substance)``.

        A volume-to-open-time curve measured with one substance (viscosity) does not
        hold for another, so a bind that delivers by volume refuses these. Ports
        without a valve or a calibration are not listed; that is
        :meth:`uncalibrated_rewarded_ports`.
        """
        out = []
        for number, port in sorted(self.ports.items()):
            if port.reward is None or port.reward.modality != LIQUID:
                continue
            valve = self.valves.get(number)
            if valve is None or valve.calibration is None:
                continue
            if port.reward.substance != valve.calibration.substance:
                out.append((number, port.reward.substance, valve.calibration.substance))
        return out

    def uncalibrated_rewarded_ports(self) -> list[int]:
        """Return the liquid-reward ports whose valve has no calibration."""
        out = []
        for number, port in sorted(self.ports.items()):
            if port.reward is None or port.reward.modality != LIQUID:
                continue
            valve = self.valves.get(number)
            if valve is None or valve.calibration is None:
                out.append(number)
        return out


def _namespace_ref(value: str) -> str:
    from murineshiftwork.config.resolve import check_reference
    from murineshiftwork.namespace.in_use import is_file_reference

    if is_file_reference(value):
        check_reference(value, parents=True)
    elif not re.fullmatch(r"[a-z][a-z0-9_-]*(@[0-9][0-9.]*)?", value):
        raise ValueError(
            f"namespace {value!r}: a built-in name (msw, msw@4.4) or a spec file "
            "(.yaml, .yml, .json)"
        )
    return value


NamespaceRef = Annotated[str, AfterValidator(_namespace_ref)]
"""The namespace a machine's or setup's runs use: a built-in name (``msw``,
``msw@4.4``) or a spec file relative to the file that names it
(:mod:`murineshiftwork.namespace.in_use`). The setup's wins over the machine's."""


class Machine(_Strict):
    """One host and its entities. Device and box names share one namespace."""

    id: Annotated[str, _id_field("machine")] | None = None
    namespace: NamespaceRef | None = None
    os: str | None = None
    paths: dict[str, str] = Field(default_factory=dict)
    services: dict[str, dict[str, Any]] = Field(default_factory=dict)
    devices: dict[str, Device] = Field(default_factory=dict)
    boxes: dict[str, Box] = Field(default_factory=dict)
    settings: Settings = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique_entity_names(self) -> Machine:
        both = sorted(set(self.devices) & set(self.boxes))
        if both:
            raise ValueError(f"names used for both a device and a box: {both}")
        return self

    @model_validator(mode="after")
    def _by_path_on_linux(self) -> Machine:
        if self.os == "windows":
            by_path = sorted(
                name
                for name, device in self.devices.items()
                if getattr(device, "port_by_path", None) is not None
            )
            if by_path:
                raise ValueError(
                    "port_by_path is a Linux bus path; on a windows machine set "
                    f"port instead (devices {by_path})"
                )
        return self


class Setup(_Strict):
    """A setup: the machine it belongs to and the entity it uses for each role."""

    id: Annotated[str, _id_field("setup")] | None = None
    machine: str
    namespace: NamespaceRef | None = None
    uses: dict[Role, str] = Field(default_factory=dict)
    settings: Settings = Field(default_factory=dict)


class Task(_Strict):
    """A task: its code version, required roles, settings and named modes.

    ``version`` is the version of the task's trial logic, set by the task package
    (level 0); every run records it. A mode is a settings block applied on top of
    the task's settings when the run selects it; it stays at the task level, so
    subject settings still win over it.
    """

    version: PositiveInt | None = None
    requires: list[Role] = Field(default_factory=list)
    settings: Settings = Field(default_factory=dict)
    modes: dict[str, Settings] = Field(default_factory=dict)


class Procedure(_Strict):
    """A maintenance or calibration procedure run on a setup without a subject.

    ``settings`` are the procedure's own keys (``cycles``, ``open_s``), not the
    settings envelope; a run finds them at ``settings.procedures.<name>``. A preset
    is a named block of the same keys applied on top, like a task mode. Which
    valves a procedure drives comes from the box, never from a preset.
    """

    requires: list[Role] = Field(default_factory=list)
    settings: dict[str, Any] = Field(default_factory=dict)
    presets: dict[str, dict[str, Any]] = Field(default_factory=dict)


class Identity(BaseModel):
    """Who a subject is; fields beyond these are kept as given.

    The subject's id is its key (``subjects.<subject_id>``), written nowhere else: a
    ``subject_id`` field here is refused. The fields the namespace in use declares
    for the subject's folder name (its ``subject_dir`` rule, e.g. an animal id and a
    tag) are written here as strings, by their names in the spec; with the key they
    build the folder name (:func:`subject_dir_of`), checked by
    :func:`check_identity`. A namespace may declare none: the folder name is then
    the key. ``ear_tag`` and ``rfid`` are the animal's tags as read, when known.
    ``aliases`` are further names ``msw run -s`` accepts for the subject.
    """

    model_config = ConfigDict(extra="allow")

    ear_tag: str | None = None
    rfid: str | None = None
    registered: IsoTimestamp | None = None
    project: str | None = None
    experiment: str | None = None
    aliases: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _no_subject_id(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and "subject_id" in data:
            raise ValueError(
                "subject_id: the subject's key is its subject id; remove the field"
            )
        return data

    def fields(self) -> dict[str, Any]:
        """Every field as given, the namespace's included."""
        return self.model_dump(exclude_unset=True)


class StateMarker(_Strict):
    """The last run whose state updates were applied to a subject's state.

    Attributes:
        run_id: that run's id.
        started_at: its start, with its zone; when two runs conflict, the one
            that started later wins.
        revision: the state revision after its updates were applied.
    """

    run_id: str
    started_at: str
    revision: str

    @field_validator("started_at")
    @classmethod
    def _aware(cls, value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"{value!r} is not an ISO 8601 date-time") from exc
        if parsed.tzinfo is None:
            raise ValueError(f"{value!r} has no time zone")
        return value


class SubjectState(_Strict):
    """Machine-written state, at the same paths as settings (``tasks.<task>...``).

    ``updated`` marks the last run applied, so a reader can tell whether this
    cache is behind the runs' ``state.jsonl`` records. It is not part of the
    state revision.
    """

    tasks: dict[str, dict[str, Any]] = Field(default_factory=dict)
    updated: StateMarker | None = None

    def revision(self) -> str:
        """Return the state revision: sha256 of the canonical JSON of ``tasks``."""
        return state_revision(self.model_dump(mode="json"))


def state_revision(state: Mapping[str, Any]) -> str:
    """Return the revision of a subject's state branch (as JSON data).

    The revision covers ``tasks`` only: the ``updated`` marker records a revision
    and cannot be part of it. A run carries the revision it resolved with
    (``ResolvedRun.state_revision``) and its state updates name it as ``basis``.
    """
    return sha256_hex({"tasks": state.get("tasks") or {}})


def check_identity(key: str, identity: Identity, namespace: Any) -> None:
    """Check a subject's identity fields against a namespace.

    A test subject (``_`` prefix) carries none of the namespace's fields: its folder
    name is its key. Any other subject carries every required field, and each field
    it carries matches the namespace's pattern (:func:`subject_dir_of`).

    Raises:
        ValueError: naming the subject, the field and the namespace.
    """
    if key.startswith("_"):
        given = [f for f in namespace.fields if getattr(identity, f, None) is not None]
        if given:
            raise ValueError(
                f"subject {key!r}: a test subject has no {', '.join(given)}; "
                "its folder name is its key"
            )
        return
    try:
        subject_dir_of(key, identity, namespace)
    except ValueError as exc:
        raise ValueError(f"subject {key!r}: identity.{exc}") from None


def check_subject(key: str, subject: Subject, namespace: Any) -> str:
    """Check a subject against the namespace a run uses and return its folder name:
    the key (:func:`~murineshiftwork.config.ids.check_subject_key`) and the
    identity fields (:func:`check_identity`).

    Raises:
        ValueError: one line naming the subject, the field and the namespace.
    """
    from murineshiftwork.config.ids import check_subject_key

    check_subject_key(key, namespace)
    check_identity(key, subject.identity, namespace)
    return subject_dir_of(key, subject.identity, namespace)


def subject_dir_of(key: str, identity: Identity, namespace: Any = None) -> str:
    """The subject's folder name: its key for a test subject, else built from the
    key and the identity fields by ``namespace``
    (:meth:`~murineshiftwork.namespace.in_use.Namespace.subject_dir`; the built-in
    namespace when not given).

    Raises:
        ValueError: a field is missing, not a string or does not match its pattern.
    """
    if key.startswith("_"):
        return key
    if namespace is None:
        from murineshiftwork.namespace.in_use import builtin_namespace

        namespace = builtin_namespace()
    return namespace.subject_dir(key, identity.fields())


def _at(where: str, settings: Mapping[str, Any], level: str) -> list[str]:
    return [f"{where}: {p}" for p in level_problems(settings, level)]


class Subject(_Strict):
    """A subject: identity, settings, and machine-written ``state``."""

    id: Annotated[str, _id_field("subject")] | None = None
    identity: Identity = Field(default_factory=Identity)
    settings: Settings = Field(default_factory=dict)
    state: SubjectState = Field(default_factory=SubjectState)

    @model_validator(mode="before")
    @classmethod
    def _no_subject_id(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and "subject_id" in data:
            raise ValueError(
                "subject_id: the subject's key is its subject id; remove the field"
            )
        return data


def check_aliases(subjects: Mapping[str, Subject]) -> None:
    """Refuse an alias that is another subject's key or alias. A folder name is
    the namespace's: a run's lookup refuses a name two subjects answer to
    (:func:`~murineshiftwork.config.subjects.find_subject`).

    Raises:
        ValueError: naming the alias and both subjects.
    """
    owner: dict[str, str] = {key: key for key in subjects}
    for key, subject in subjects.items():
        for alias in subject.identity.aliases:
            other = owner.get(alias)
            if other is not None and other != key:
                raise ValueError(
                    f"subject {key!r}: alias {alias!r} already names subject {other!r}"
                )
            owner[alias] = key


SERVICE_HOST_KEYS: Final = frozenset({"url", "token"})
"""Keys of a service block that name where it is or how to log in: facts of the
executing host, written in the host file, never in the config."""


def endpoint_keys(value: Any, path: str) -> Iterator[str]:
    """Yield the path of every endpoint key or secret reference inside ``value``."""
    if isinstance(value, dict):
        if set(value) == {"secret"}:
            yield path
            return
        for key, item in value.items():
            here = f"{path}.{key}"
            if key in SERVICE_HOST_KEYS:
                yield here
            else:
                yield from endpoint_keys(item, here)
    elif isinstance(value, list):
        for i, item in enumerate(value):
            yield from endpoint_keys(item, f"{path}.{i}")


class ConfigDocument(_Strict):
    """The merged config: every file is a fragment of one document of this shape.

    Subject keys are subject ids (test subjects starting with ``_`` aside), no
    alias is another subject's key or alias (:func:`check_aliases`), and ids are
    unique across machines, devices, boxes, setups and subjects. What a namespace
    says of a subject (the key's pattern, its identity fields) is checked against
    the namespace a run uses (:func:`check_subject`), not here: the config names
    the namespace per machine and setup.
    """

    schema_version: Literal[3] = SCHEMA_VERSION
    machines: dict[str, Machine] = Field(default_factory=dict)
    setups: dict[str, Setup] = Field(default_factory=dict)
    tasks: dict[str, Task] = Field(default_factory=dict)
    procedures: dict[str, Procedure] = Field(default_factory=dict)
    subjects: dict[str, Subject] = Field(default_factory=dict)

    @field_validator("subjects")
    @classmethod
    def _subject_keys(cls, value: dict[str, Subject]) -> dict[str, Subject]:
        for key in value:
            check_subject_key(key)
        check_aliases(value)
        return value

    @model_validator(mode="after")
    def _settings_levels(self) -> ConfigDocument:
        problems: list[str] = []
        for name, machine in self.machines.items():
            problems += _at(f"machines.{name}", machine.settings, "machine")
        for name, setup in self.setups.items():
            problems += _at(f"setups.{name}", setup.settings, "setup")
        for name, task in self.tasks.items():
            problems += _at(f"tasks.{name}", task.settings, "task")
            for mode, block in task.modes.items():
                problems += _at(f"tasks.{name}.modes.{mode}", block, "mode")
        for name, subject in self.subjects.items():
            problems += _at(f"subjects.{name}", subject.settings, "subject")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @model_validator(mode="after")
    def _services_hold_no_endpoints(self) -> ConfigDocument:
        problems = [
            f"{where}: endpoints and tokens belong in the host file "
            "(~/.msw-machine.yaml) or --host-set, not the config"
            for m_name, machine in self.machines.items()
            for s_name, service in machine.services.items()
            for where in endpoint_keys(service, f"machines.{m_name}.services.{s_name}")
        ]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @model_validator(mode="after")
    def _devices_hold_no_endpoints(self) -> ConfigDocument:
        from murineshiftwork.config.endpoints import config_device_problems

        raw = {
            "machines": {
                m_name: {
                    "devices": {
                        d_name: device.model_dump(mode="json", exclude_none=True)
                        for d_name, device in machine.devices.items()
                    }
                }
                for m_name, machine in self.machines.items()
            }
        }
        problems = [
            f"{'.'.join(path)}: {message}"
            for path, message in config_device_problems(raw)
        ]
        if problems:
            raise ValueError("; ".join(problems))
        return self

    @model_validator(mode="after")
    def _unique_ids(self) -> ConfigDocument:
        owners: dict[str, str] = {}
        for owner, entity_id in self._ids():
            if entity_id in owners:
                raise ValueError(
                    f"id {entity_id!r} is used by both {owners[entity_id]} and {owner}"
                )
            owners[entity_id] = owner
        return self

    def _ids(self) -> Iterator[tuple[str, str]]:
        for m_name, machine in self.machines.items():
            if machine.id:
                yield f"machines.{m_name}", machine.id
            for d_name, device in machine.devices.items():
                if device.id:
                    yield f"machines.{m_name}.devices.{d_name}", device.id
            for b_name, box in machine.boxes.items():
                if box.id:
                    yield f"machines.{m_name}.boxes.{b_name}", box.id
        for s_name, setup in self.setups.items():
            if setup.id:
                yield f"setups.{s_name}", setup.id
        for subj_name, subject in self.subjects.items():
            if subject.id:
                yield f"subjects.{subj_name}", subject.id
