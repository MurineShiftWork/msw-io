"""Resolve a run request against a config document into a ``ResolvedRun``.

Resolution is pure apart from the optional reference hook: it reads no host state, no
host file and no environment, so the same document and request give the same
``ResolvedRun`` on any host.

Order of work:

1. Select the setup, its machine, the task (a task without a site entry resolves
   from package defaults alone) and the subject.
2. Check, before anything is built, that the setup can serve the task: every role
   the task requires is filled; each role is filled by an entity of an accepted
   type (the ``box`` role by a box, every other role by a device of a type in
   :data:`~murineshiftwork.config.models.ROLE_DEVICE_TYPES`); every liquid-reward
   port of the box has a calibrated valve; and every ``settings.tasks.<t>`` block
   taking part in the run names a known task.
3. Inline the files that selected devices reference (:data:`FILE_REFERENCES`), so
   the payload carries no file references.
4. Merge settings by level: package defaults < machine < setup < task < mode <
   subject < run. At every level only the running task's ``tasks.<task>`` block is
   kept (shared keys plain, task keys under the task's name), so one task's settings
   never reach another. ``null`` is a value; the inherit marker keeps the level
   below.
5. Collect secret names, record provenance and package versions, and hash.

**File references** are relative to the config root, whichever file holds them, so
a one-file config and the same config split over many files inline the same files.
They are written with ``/``, never leave the root (``..``, absolute paths, drive
letters, backslashes and symlinks out of the tree are refused) and are never
interpolated: ``${...}`` variables are host facts, expanded at bind.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import TypeAdapter, ValidationError

from murineshiftwork.config.canonical import sha256_hex
from murineshiftwork.config.errors import (
    ConfigError,
    RequirementError,
    UnknownNameError,
    UnresolvedReferenceError,
)
from murineshiftwork.config.loader import LoadedConfig
from murineshiftwork.config.merge import (
    KeyPath,
    deep_merge,
    iter_leaves,
    to_jsonable,
    to_pointer,
)
from murineshiftwork.config.models import (
    BOX_ROLE,
    ROLE_DEVICE_TYPES,
    ConfigDocument,
    Settings,
    Task,
)
from murineshiftwork.config.request import RunRequest
from murineshiftwork.config.run import (
    EntityRef,
    Level,
    ResolvedMachine,
    ResolvedRun,
    RunSource,
    Source,
    TaskRef,
)
from murineshiftwork.config.strict_yaml import load_yaml

ReferenceLoader = Callable[[str], Any]
"""Hook that returns the parsed content of a file referenced from the config."""

FILE_REFERENCES: Mapping[str, tuple[str, ...]] = {"cameras": ("config",)}
"""Device fields that hold a file reference, by device type."""

MSW_IO_DIST = "msw-io"

_DRIVE = re.compile(r"^[A-Za-z]:")
_SETTINGS = TypeAdapter(Settings)


def check_reference(reference: str) -> PurePosixPath:
    """Return a file reference as a relative POSIX path, refusing any other form.

    Raises:
        UnresolvedReferenceError: for an empty, absolute, drive-lettered,
            backslashed, home-relative, interpolated or ``..`` reference.
    """
    rel = PurePosixPath(reference)
    problem = None
    if not reference or reference in (".", "./"):
        problem = "is empty"
    elif "\\" in reference or _DRIVE.match(reference):
        problem = "must use '/' and no drive letter"
    elif rel.is_absolute() or reference.startswith("~"):
        problem = "must be relative to the config root"
    elif "$" in reference:
        problem = "cannot use variables; they are expanded on the executing host"
    elif ".." in rel.parts:
        problem = "must stay inside the config root"
    if problem:
        raise UnresolvedReferenceError(f"file reference {reference!r} {problem}")
    return rel


def file_reference_loader(root: str | Path) -> ReferenceLoader:
    """Return a hook that reads referenced YAML or JSON files inside ``root``.

    The reference is checked with :func:`check_reference`, then the file is
    resolved with symlinks followed and must still lie inside ``root``. YAML is read
    by the strict loader; ``.json`` files by a JSON parser that refuses duplicate
    keys and non-finite numbers.
    """
    base = Path(root).resolve()

    def load(reference: str) -> Any:
        rel = check_reference(reference)
        try:
            path = base.joinpath(*rel.parts).resolve(strict=True)
        except (FileNotFoundError, NotADirectoryError):
            raise UnresolvedReferenceError(
                f"referenced file {reference!r} not found"
            ) from None
        if not path.is_relative_to(base):
            raise UnresolvedReferenceError(
                f"file reference {reference!r} leads outside the config root"
            )
        if not path.is_file():
            raise UnresolvedReferenceError(
                f"file reference {reference!r} is not a file"
            )
        text = path.read_text(encoding="utf-8")
        if path.suffix.lower() == ".json":
            return _strict_json(text, reference)
        return load_yaml(text, reference)

    return load


def scope_settings(settings: Mapping[str, Any] | None, task: str) -> dict[str, Any]:
    """Return settings with only the running task's ``tasks.<task>`` block kept."""
    out = {k: v for k, v in (settings or {}).items() if k != "tasks"}
    block = ((settings or {}).get("tasks") or {}).get(task)
    if block is not None:
        out["tasks"] = {task: block}
    return out


def defaults_sha256(package_defaults: Mapping[str, Any]) -> str:
    """Return the hash of a task package's level-0 defaults, as runs record it.

    The executing host compares this with the hash of its own installed defaults.
    """
    return sha256_hex(to_jsonable(package_defaults))


def resolve(
    config: ConfigDocument | LoadedConfig,
    request: RunRequest,
    *,
    package_defaults: Mapping[str, Any] | None = None,
    task_version: int | None = None,
    package_versions: Mapping[str, str] | None = None,
    known_tasks: Iterable[str] = (),
    source: RunSource | None = None,
    resolved_by: str = "local",
    load_reference: ReferenceLoader | None = None,
    file_references: Mapping[str, tuple[str, ...]] = FILE_REFERENCES,
) -> ResolvedRun:
    """Resolve one session request into a self-contained, hashed payload.

    Args:
        config: the config, either as loaded (with sources, root and source)
            or as a bare document (provenance then has levels but no files).
        request: what to run; its ``overrides`` are the run level.
        package_defaults: the task package's own settings, the lowest level.
        task_version: the version of the task's trial logic, from the task
            package. A ``version`` in the document's task entry is used when
            this is not given.
        package_versions: distribution name to version of the packages used to
            resolve (the task package); the installed msw-io version is added
            unless given here.
        known_tasks: task names known besides the document's (installed task
            packages). When given, the running task must be one of them or have
            a document entry.
        source: where the config came from; defaults to the loaded config's.
        resolved_by: ``local`` or the name of the resolving server.
        load_reference: hook that inlines referenced files; defaults to reading
            inside the loaded config's root.
        file_references: device fields that hold a file reference, by type.

    Raises:
        ConfigError: for a request of a kind that does not resolve yet, invalid
            package defaults, or a task version that conflicts with the document.
        UnknownNameError: for an undefined setup, machine, subject, mode, task,
            entity named in ``uses``, or ``settings.tasks.<t>`` block.
        RequirementError: when a required role is not filled, a role is filled by
            an entity of the wrong type, or a liquid-reward port of the box has no
            calibrated valve.
        UnresolvedReferenceError: when a referenced file cannot be inlined.
    """
    if request.kind != "session":
        raise ConfigError(f"runs of kind {request.kind!r} do not resolve yet")
    assert request.subject is not None and request.task is not None
    subject, task, setup, mode = (
        request.subject,
        request.task,
        request.setup,
        request.mode,
    )
    if isinstance(config, LoadedConfig):
        doc, sources = config.document, config.sources
        source = source or config.source
        if load_reference is None and config.root is not None:
            load_reference = file_reference_loader(config.root)
    else:
        doc, sources = config, {}

    setup_cfg = _pick(doc.setups, setup, "setup")
    machine_name = setup_cfg.machine
    machine_cfg = _pick(doc.machines, machine_name, f"machine (of setup {setup!r})")
    subject_cfg = _pick(doc.subjects, subject, "subject")
    extra_tasks = set(known_tasks)
    if extra_tasks and task not in doc.tasks and task not in extra_tasks:
        raise UnknownNameError(f"unknown task {task!r}")
    task_cfg = doc.tasks.get(task, Task())
    if mode is not None and mode not in task_cfg.modes:
        raise UnknownNameError(
            f"task {task!r} has no mode {mode!r} (modes: {sorted(task_cfg.modes)})"
        )
    version_used = _task_version(task, task_cfg, task_version)
    defaults = _validated_settings(package_defaults, "package defaults")

    _check_roles(setup, setup_cfg.uses, task, task_cfg.requires, machine_cfg)

    levels: list[tuple[Level, Mapping[str, Any] | None, KeyPath | None]] = [
        ("defaults", defaults, None),
        ("machine", machine_cfg.settings, ("machines", machine_name, "settings")),
        ("setup", setup_cfg.settings, ("setups", setup, "settings")),
        ("task", task_cfg.settings, ("tasks", task, "settings")),
    ]
    if mode is not None:
        levels.append(("mode", task_cfg.modes[mode], ("tasks", task, "modes", mode)))
    levels += [
        ("subject", subject_cfg.settings, ("subjects", subject, "settings")),
        ("run", request.overrides, None),
    ]
    _check_task_blocks(levels, task, set(doc.tasks) | extra_tasks | {task})

    provenance: dict[KeyPath, Source] = {}

    def copy_sources(
        doc_prefix: KeyPath, payload_prefix: KeyPath, level: Level
    ) -> None:
        n = len(doc_prefix)
        for key, label in sources.items():
            if key[:n] == doc_prefix:
                provenance[payload_prefix + key[n:]] = Source(level=level, file=label)

    m_path: KeyPath = ("machines", machine_name)
    devices: dict[str, Any] = {}
    boxes: dict[str, Any] = {}
    for role, name in setup_cfg.uses.items():
        if role == BOX_ROLE:
            copy_sources((*m_path, "boxes", name), ("boxes", name), "machine")
            boxes[name] = machine_cfg.boxes[name].model_dump(
                mode="json", exclude_unset=True
            )
        elif name not in devices:
            copy_sources((*m_path, "devices", name), ("devices", name), "machine")
            devices[name] = _inline_device(
                name,
                machine_cfg.devices[name].model_dump(mode="json", exclude_unset=True),
                load_reference,
                file_references,
                provenance,
            )

    for key in ("id", "os", "paths", "services"):
        copy_sources((*m_path, key), ("machine", key), "machine")
    copy_sources(("setups", setup, "id"), ("setup", "id"), "setup")
    copy_sources(("setups", setup, "uses"), ("uses",), "setup")
    copy_sources(("tasks", task, "version"), ("task", "version"), "task")
    copy_sources(("tasks", task, "requires"), ("requires",), "task")
    copy_sources(("subjects", subject, "id"), ("subject", "id"), "subject")
    copy_sources(("subjects", subject, "identity"), ("identity",), "subject")
    copy_sources(("subjects", subject, "state", "tasks", task), ("state",), "subject")

    settings: dict[str, Any] = {}
    settings_prov: dict[KeyPath, Source] = {}
    for level, block, doc_prefix in levels:
        scoped = to_jsonable(scope_settings(block, task))
        label = _labeller(level, doc_prefix, sources)
        deep_merge(settings, scoped, settings_prov, label, inherit="keep")
    settings.setdefault("tasks", {}).setdefault(task, {})
    for leaf, src in settings_prov.items():
        provenance[("settings", *leaf)] = src

    services = to_jsonable(machine_cfg.services)
    secrets = sorted(
        set(find_secrets(settings).values())
        | set(find_secrets(devices).values())
        | set(find_secrets(services).values())
    )
    packages = {MSW_IO_DIST: _installed_version(MSW_IO_DIST)}
    packages.update(package_versions or {})

    run = ResolvedRun(
        kind=request.kind,
        run_id=request.run_id,
        container=request.container,
        parent_run_id=request.parent_run_id,
        group=request.group,
        source=source or RunSource(),
        resolved_by=resolved_by,
        machine=ResolvedMachine(
            name=machine_name,
            id=machine_cfg.id,
            os=machine_cfg.os,
            paths=machine_cfg.paths,
            services=services,
        ),
        setup=EntityRef(name=setup, id=setup_cfg.id),
        subject=EntityRef(name=subject, id=subject_cfg.id),
        task=TaskRef(name=task, version=version_used),
        mode=mode,
        requires=tuple(task_cfg.requires),
        uses=dict(setup_cfg.uses),
        devices=devices,
        boxes=boxes,
        settings=settings,
        state=to_jsonable(subject_cfg.state.tasks.get(task, {})),
        state_revision=sha256_hex(subject_cfg.state.model_dump(mode="json")),
        identity=subject_cfg.identity.model_dump(mode="json", exclude_unset=True),
        secrets_required=tuple(secrets),
        provenance={to_pointer(k): v for k, v in sorted(provenance.items())},
        packages=packages,
        defaults_sha256=None if defaults is None else defaults_sha256(defaults),
    )
    return run.with_hash()


def find_secrets(payload: Any) -> dict[str, str]:
    """Return JSON pointer to secret name for every ``{secret: name}`` in ``payload``."""
    found: dict[str, str] = {}

    def walk(value: Any, path: KeyPath) -> None:
        if isinstance(value, Mapping):
            if set(value) == {"secret"} and isinstance(value["secret"], str):
                found[to_pointer(path)] = value["secret"]
                return
            for k, v in value.items():
                walk(v, (*path, str(k)))
        elif isinstance(value, list | tuple):
            for i, v in enumerate(value):
                walk(v, (*path, str(i)))

    walk(payload, ())
    return dict(sorted(found.items()))


def _check_roles(
    setup: str,
    uses: Mapping[str, str],
    task: str,
    requires: Iterable[str],
    machine: Any,
) -> None:
    missing = [role for role in requires if role not in uses]
    if missing:
        raise RequirementError(
            f"task {task!r} requires roles {missing} that setup {setup!r} does not "
            f"fill (it fills {sorted(uses)})"
        )
    for role, name in uses.items():
        if role == BOX_ROLE:
            if name not in machine.boxes:
                raise UnknownNameError(
                    f"setup {setup!r} uses {name!r} as 'box', but its machine has "
                    "no box of that name"
                )
            ports = machine.boxes[name].uncalibrated_rewarded_ports()
            if ports:
                raise RequirementError(
                    f"box {name!r} (setup {setup!r}) has liquid-reward ports "
                    f"{ports} without a calibrated valve"
                )
            continue
        if name not in machine.devices:
            raise UnknownNameError(
                f"setup {setup!r} uses {name!r} as {role!r}, but its machine has "
                "no device of that name"
            )
        device_type = machine.devices[name].type
        if device_type not in ROLE_DEVICE_TYPES[role]:
            raise RequirementError(
                f"setup {setup!r} uses {name!r} as {role!r}, but it is a "
                f"{device_type!r} device; {role!r} takes "
                f"{sorted(ROLE_DEVICE_TYPES[role])}"
            )


def _check_task_blocks(
    levels: Iterable[tuple[Level, Mapping[str, Any] | None, KeyPath | None]],
    task: str,
    known: set[str],
) -> None:
    for level, block, doc_prefix in levels:
        unknown = sorted(set((block or {}).get("tasks") or {}) - known)
        if unknown:
            where = ".".join(doc_prefix) if doc_prefix else f"the {level} level"
            raise UnknownNameError(
                f"{where}: settings.tasks names unknown tasks {unknown} "
                f"(known: {sorted(known)})"
            )


def _task_version(task: str, task_cfg: Task, given: int | None) -> int | None:
    if given is not None and task_cfg.version is not None and given != task_cfg.version:
        raise ConfigError(
            f"task {task!r}: the config declares version {task_cfg.version}, the "
            f"task package {given}"
        )
    return given if given is not None else task_cfg.version


def _validated_settings(value: Mapping[str, Any] | None, what: str) -> Any:
    if value is None:
        return None
    try:
        return _SETTINGS.validate_python(to_jsonable(value))
    except (TypeError, ValueError, ValidationError) as exc:
        raise ConfigError(f"{what} are not valid settings: {exc}") from exc


def _installed_version(dist: str) -> str:
    try:
        return version(dist)
    except PackageNotFoundError:
        return "unknown"


def _pick(collection: Mapping[str, Any], name: str, what: str) -> Any:
    if name not in collection:
        raise UnknownNameError(
            f"unknown {what} {name!r} (defined: {sorted(collection)})"
        )
    return collection[name]


def _labeller(
    level: Level, doc_prefix: KeyPath | None, sources: Mapping[KeyPath, str]
) -> Callable[[KeyPath], Source]:
    def label(leaf: KeyPath) -> Source:
        file = None if doc_prefix is None else sources.get(doc_prefix + leaf)
        return Source(level=level, file=file)

    return label


def _inline_device(
    name: str,
    spec: dict[str, Any],
    load_reference: ReferenceLoader | None,
    file_references: Mapping[str, tuple[str, ...]],
    provenance: dict[KeyPath, Source],
) -> dict[str, Any]:
    for field in file_references.get(spec["type"], ()):
        reference = spec.get(field)
        if reference is None:
            continue
        if not isinstance(reference, str):
            raise UnresolvedReferenceError(
                f"device {name!r}: {field!r} must be a file reference, found "
                f"{type(reference).__name__}"
            )
        check_reference(reference)
        if load_reference is None:
            raise UnresolvedReferenceError(
                f"device {name!r} references {reference!r} in {field!r}, and no "
                "reference loader is available to inline it"
            )
        try:
            content = to_jsonable(load_reference(reference))
        except (TypeError, ValueError) as exc:
            if isinstance(exc, ConfigError):
                raise
            raise UnresolvedReferenceError(f"{reference}: {exc}") from exc
        spec[field] = {
            "file": reference,
            "content_sha256": sha256_hex(content),
            "content": content,
        }
        prefix = ("devices", name, field)
        written_in = provenance.pop(prefix, Source(level="machine"))
        provenance[(*prefix, "file")] = written_in
        from_file = Source(level="machine", file=reference)
        provenance[(*prefix, "content_sha256")] = from_file
        for leaf, _ in iter_leaves(content, (*prefix, "content")):
            provenance[leaf] = from_file
    return spec


def _strict_json(text: str, label: str) -> Any:
    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, value in pairs:
            if key in out:
                raise UnresolvedReferenceError(f"{label}: duplicate key {key!r}")
            out[key] = value
        return out

    def no_constant(name: str) -> Any:
        raise UnresolvedReferenceError(f"{label}: {name} is not a JSON number")

    try:
        return json.loads(
            text, object_pairs_hook=no_duplicates, parse_constant=no_constant
        )
    except json.JSONDecodeError as exc:
        raise UnresolvedReferenceError(f"{label}: {exc}") from exc
