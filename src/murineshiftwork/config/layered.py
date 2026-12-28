"""Prototype: one master document, resolved by the run's layer order.

Not used by any command. It sits beside :mod:`.loader` and :mod:`.resolve` to test a
config shape in which precedence comes from the run's level order alone, never from
file order or a scoping key.

**Document.** Every file is a fragment of one document with the sections
``machines``, ``setups``, ``tasks``, ``procedures``, ``subjects`` and ``run``; ``run``
comes from the run's ``-f`` files only. A key path may be defined in one tree file
only (:func:`~.loader.check_exclusive`); ``state/`` files are applied over the
hand-written values and ``-f`` files over everything, later files winning.

**Overlays** mirror the top-level shape, nested under their owner:
``setups.S.tasks.t.settings.x`` has the shape of ``tasks.t.settings.x`` and applies
only to runs on setup ``S``. Which owner holds what is closed (:data:`OWNER_KEYS`):

| Owner | Entity keys | Overlays |
|---|---|---|
| ``machines.M`` | ``id os paths services devices boxes`` | ``settings tasks procedures`` |
| ``setups.S`` | ``id machine uses`` | ``settings tasks procedures`` |
| ``subjects.s`` | ``id identity state`` | ``settings tasks`` |
| ``run`` | | ``settings tasks procedures`` |

An overlay's ``tasks.t`` holds ``settings``, ``modes`` and ``mode`` (``run``: no
``modes``); its ``procedures.p`` holds ``settings``, ``presets`` and ``preset``
(``run``: no ``presets``). Hardware, ``uses``, identity, ids, state, ``version`` and
``requires`` are never overlaid, and no overlay sits inside another.

**Settings.** An owner's ``settings`` hold the core keys (:data:`CORE_KEYS`). A
task's settings and mode blocks (``...tasks.t.settings``, ``...tasks.t.modes.m``)
hold the core keys and the task's own keys side by side; in the payload the task's
keys land at ``settings.tasks.<t>`` as before. A procedure's blocks hold its own flat
keys, which land at ``settings.procedures.<p>``.

**Layers** for task ``t`` in mode ``m``, lowest first (:func:`resolve_layered`)::

    package defaults[t]
    tasks.t.settings       < tasks.t.modes.m   (package mode m, then the config's)
    machines.M.settings    < machines.M.tasks.t.settings < machines.M.tasks.t.modes.m
    setups.S.settings      < setups.S.tasks.t.settings   < setups.S.tasks.t.modes.m
    subjects.s.settings    < subjects.s.tasks.t.settings < subjects.s.tasks.t.modes.m
    run.settings           < run.tasks.t.settings        < -ts (request overrides)

A procedure follows the same shape with ``presets`` and ``procedures.p``; a check
takes the owners' ``settings`` only.

**Mode selection** comes first: ``tasks.t.mode`` in any layer, the latest layer
winning, then ``-m`` (the request's mode) over all of them. The chosen mode must be
defined by the package or by a ``modes`` block of a layer taking part in the run.
``preset`` works the same way for procedures.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from msw_plugin_api.sections import ClaimSet
from pydantic import ValidationError

from murineshiftwork.config.claims import (
    check_document,
    check_settings,
    claim_set,
    entity_sections,
    file_fields,
    run_claims_sha256,
    used_claims,
)
from murineshiftwork.config.errors import (
    ConfigError,
    ConfigValidationError,
    SchemaVersionError,
    UnknownNameError,
    UnresolvedReferenceError,
)
from murineshiftwork.config.frozen import FrozenDict
from murineshiftwork.config.loader import (
    HOST_FILE_KEYS,
    LoadedConfig,
    _describe,
    _drop_orphan_state,
    _in_files,
    check_exclusive,
    fragment_kind,
    labelled_files,
    locate,
    read_files,
    setup_findings,
    source_label,
)
from murineshiftwork.config.merge import (
    History,
    KeyPath,
    deep_merge,
    get_path,
    to_jsonable,
    to_pointer,
)
from murineshiftwork.config.models import (
    BOX_ROLE,
    SCHEMA_VERSION,
    SECTIONS,
    ConfigDocument,
    Procedure,
    Subject,
    Task,
)
from murineshiftwork.config.provenance import (
    LeafProvenance,
    Provenance,
    Resolution,
    ValueOrigin,
    iter_payload_leaves,
)
from murineshiftwork.config.request import RunRequest
from murineshiftwork.config.resolve import (
    CLI_SET,
    MSW_IO_DIST,
    ReferenceLoader,
    _check_roles,
    _inline_device,
    _installed_version,
    _Label,
    _pick,
    _Rules,
    _strict_json,
    _task_version,
    _Trace,
    _validated_settings,
    check_reference,
    defaults_sha256,
    file_reference_loader,
    find_secrets,
)
from murineshiftwork.config.run import (
    EntityRef,
    Level,
    ProcedureRef,
    ResolvedMachine,
    ResolvedRun,
    RunSource,
    TaskRef,
)
from murineshiftwork.config.settings import (
    SettingsEnvelope,
    check_envelope,
    level_problem_keys,
    level_problems,
)
from murineshiftwork.config.strict_yaml import load_yaml, load_yaml_lines

RUN = "run"
LAYERED_SECTIONS = (*SECTIONS, RUN)
"""Top-level sections of the master document; ``run`` from ``-f`` files only."""

CORE_KEYS: frozenset[str] = frozenset(SettingsEnvelope.model_fields) - {
    "tasks",
    "procedures",
    "by_task",
}
"""Settings keys core owns; the same at every owner and inside a task's blocks."""

OVERLAY_KEYS = frozenset({"settings", "tasks", "procedures"})

OWNER_KEYS: Mapping[str, tuple[frozenset[str], frozenset[str]]] = {
    "machines": (
        frozenset({"id", "os", "paths", "services", "devices", "boxes"}),
        OVERLAY_KEYS,
    ),
    "setups": (frozenset({"id", "machine", "uses"}), OVERLAY_KEYS),
    "subjects": (
        frozenset({"id", "identity", "state"}),
        frozenset({"settings", "tasks"}),
    ),
    RUN: (frozenset(), OVERLAY_KEYS),
}
"""Per owner section: its entity keys and the overlays it may hold."""

TASK_KEYS = frozenset({"version", "requires", "settings", "modes", "mode"})
PROCEDURE_KEYS = frozenset({"requires", "settings", "presets", "preset"})
OVERLAY_TASK_KEYS = frozenset({"settings", "modes", "mode"})
OVERLAY_PROCEDURE_KEYS = frozenset({"settings", "presets", "preset"})
RUN_TASK_KEYS = frozenset({"settings", "mode"})
RUN_PROCEDURE_KEYS = frozenset({"settings", "preset"})

_OWNER_LEVEL = {
    "machines": "machine",
    "setups": "setup",
    "subjects": "subject",
    RUN: RUN,
}


# --- loading ---------------------------------------------------------------------


@dataclass
class LayeredConfig(LoadedConfig):
    """A merged master document with where each value came from.

    ``document`` holds the entity part only, validated by today's models (owner
    settings with the core keys, tasks with ``version`` and ``requires``,
    procedures with ``requires``); ``raw`` is the whole merged document as data,
    overlays included. ``hashes`` is the sha256 of every file by label;
    ``references`` the referenced files' text by path when the config came from a
    bundle (``None`` when it came from a directory).
    """

    raw: dict[str, Any] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)
    references: dict[str, str] | None = None


def check_layered_fragment(
    fragment: Any, label: str, source_id: str | None = None
) -> dict[str, Any]:
    """Return a fragment's sections after checking its version and top-level keys.

    Raises:
        SchemaVersionError: when ``schema_version`` is missing or not 3.
        ConfigError: for a fragment that is not a mapping, a host file, an unknown
            section, or a ``run`` section outside a ``-f`` file.
    """
    if fragment is None:
        fragment = {}
    if not isinstance(fragment, Mapping):
        raise ConfigError(f"{label}: a config file must be a mapping")
    version = fragment.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise SchemaVersionError(
            f"{label}: schema_version is {version!r}, this loader reads "
            f"{SCHEMA_VERSION} only"
        )
    body = {k: v for k, v in fragment.items() if k != "schema_version"}
    host_keys = sorted(str(k) for k in body if k in HOST_FILE_KEYS)
    if host_keys:
        raise ConfigError(
            f"{label}: top-level keys {host_keys} belong to the host file"
        )
    unknown = sorted(str(k) for k in body if k not in LAYERED_SECTIONS)
    if unknown:
        raise ConfigError(
            f"{label}: unknown top-level keys {unknown}; allowed: "
            f"{list(LAYERED_SECTIONS)}"
        )
    if RUN in body and fragment_kind(label, source_id) != "cli":
        raise ConfigError(
            f"{label}: the run section belongs to the run's own -f files, not the tree"
        )
    return body


def load_layered(
    root: str | Path | None,
    extra_files: Sequence[str | Path] = (),
    *,
    source: RunSource | None = None,
    claims: ClaimSet | None = None,
) -> LayeredConfig:
    """Load a config tree (or none, with ``root=None``) and ``-f`` files into one
    master document.

    Raises:
        ConfigError: as :func:`merge_layered`, and for unreadable files.
    """
    source = source or RunSource()
    base = Path(root) if root is not None else None
    fragments, lines, hashes = read_files(labelled_files(base, extra_files, source.id))
    return merge_layered(
        fragments,
        lines=lines,
        hashes=hashes,
        root=base,
        source=source,
        claims=claims,
    )


def merge_layered(
    fragments: Sequence[tuple[str, Any]],
    *,
    lines: Mapping[str, Mapping[KeyPath, int]] | None = None,
    hashes: Mapping[str, str] | None = None,
    root: Path | None = None,
    source: RunSource | None = None,
    claims: ClaimSet | None = None,
    references: dict[str, str] | None = None,
) -> LayeredConfig:
    """Merge parsed fragments into one master document and check its shape.

    Order: tree files, then ``state/`` files, then ``-f`` files, each group in the
    order given; a path defined by two tree files (or two state files) is refused.

    Raises:
        SchemaVersionError: a fragment is not schema version 3.
        ConfigError: a fragment is malformed or two tree files define one path.
        ConfigValidationError: an overlay holds a key it may not hold, a settings
            block does not validate, or the entity part does not validate; each
            problem names its file and line.
    """
    source = source or RunSource()
    checked = [
        (label, check_layered_fragment(frag, label, source.id))
        for label, frag in fragments
    ]
    order = {"tree": 0, "state": 1, "cli": 2}
    checked.sort(key=lambda item: order[fragment_kind(item[0], source.id)])
    checked, orphans = _drop_orphan_state(checked, root or Path(), source.id)
    check_exclusive(checked, lines, source.id)
    raw: dict[str, Any] = {}
    sources: dict[KeyPath, str] = {}
    history: History[str] = {}
    for label, body in checked:
        try:
            data = to_jsonable(body)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{label}: {exc}") from exc
        deep_merge(raw, data, sources, label, inherit="drop", history=history)

    def line_of(file: str | None, path: KeyPath) -> int | None:
        return ((lines or {}).get(file or "") or {}).get(path)

    problems = shape_problems(raw)
    if problems:
        raise ConfigValidationError(
            "\n".join(
                [f"config does not validate ({len(problems)} errors):"]
                + [
                    f"  {message} (in {_where(sources, line_of, path)})"
                    for path, message in problems
                ]
            )
        )
    entities = entity_document(raw)
    try:
        document = ConfigDocument.model_validate(entities)
    except ValidationError as exc:
        raise ConfigValidationError(_describe(exc, sources)) from exc
    claims = claim_set(claims)
    findings = check_document(entities, claims) + setup_findings(entities)
    errors = [f for f in findings if f.severity == "error"]
    if errors:
        raise ConfigValidationError(
            "\n".join(
                [f"config does not validate ({len(errors)} errors):"]
                + [f"  {f}{_in_files(sources, f.where)}" for f in errors]
            )
        )
    return LayeredConfig(
        document=document,
        sources=sources,
        root=root,
        source=source,
        files=[label for label, _ in checked],
        history=history,
        lines={
            (label, path): line
            for label, by_path in (lines or {}).items()
            for path, line in by_path.items()
        },
        claims=claims,
        warnings=[f for f in findings if f.severity == "warning"] + orphans,
        raw=raw,
        hashes=dict(hashes or {}),
        references=references,
    )


def _where(sources: Mapping[KeyPath, str], line_of: Any, path: KeyPath) -> str:
    file, line = locate(sources, line_of, path)
    return f"{file or '?'}{f':{line}' if line else ''}"


def entity_document(raw: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a master document today's models validate: entities, owner
    settings (core keys), task ``version`` and ``requires``, procedure
    ``requires``. Overlays and ``run`` are left out."""
    out: dict[str, Any] = {}
    for section in ("machines", "setups", "subjects"):
        entity_keys = OWNER_KEYS[section][0] | {"settings"}
        out[section] = {
            name: {k: v for k, v in entity.items() if k in entity_keys}
            for name, entity in (raw.get(section) or {}).items()
            if isinstance(entity, Mapping)
        }
    out["tasks"] = {
        name: {k: v for k, v in task.items() if k in ("version", "requires")}
        for name, task in (raw.get("tasks") or {}).items()
        if isinstance(task, Mapping)
    }
    out["procedures"] = {
        name: {k: v for k, v in proc.items() if k == "requires"}
        for name, proc in (raw.get("procedures") or {}).items()
        if isinstance(proc, Mapping)
    }
    return out


def shape_problems(raw: Mapping[str, Any]) -> list[tuple[KeyPath, str]]:
    """Every key the overlay whitelist refuses, and every settings block that does
    not validate, as ``(key path, message)``."""
    out: list[tuple[KeyPath, str]] = []

    def keys_of(value: Any, path: KeyPath, allowed: frozenset[str], what: str) -> bool:
        if not isinstance(value, Mapping):
            out.append((path, f"{'.'.join(path)}: {what} must be a mapping"))
            return False
        for key in value:
            if key not in allowed:
                out.append(
                    (
                        (*path, str(key)),
                        f"{'.'.join((*path, str(key)))}: {what} cannot hold "
                        f"{key!r} (allowed: {', '.join(sorted(allowed))})",
                    )
                )
        return True

    def core(value: Any, path: KeyPath, level: str) -> None:
        if not isinstance(value, Mapping):
            out.append((path, f"{'.'.join(path)}: settings must be a mapping"))
            return
        extra = sorted(str(k) for k in value if k not in CORE_KEYS)
        for key in extra:
            out.append(
                (
                    (*path, key),
                    f"{'.'.join((*path, key))}: not a core settings key; a task's "
                    "keys go under <owner>.tasks.<task>.settings",
                )
            )
        block = {k: v for k, v in value.items() if k in CORE_KEYS}
        _envelope(block, path, level, out)

    def task_block(value: Any, path: KeyPath, level: str) -> None:
        if not isinstance(value, Mapping):
            out.append((path, f"{'.'.join(path)}: must be a mapping"))
            return
        for key in ("tasks", "procedures", "by_task"):
            if key in value:
                out.append(
                    (
                        (*path, key),
                        f"{'.'.join((*path, key))}: no overlay inside an overlay; "
                        "a task's block holds core keys and the task's own keys",
                    )
                )
        block = {k: v for k, v in value.items() if k in CORE_KEYS}
        _envelope(block, path, level, out)

    def flat_block(value: Any, path: KeyPath) -> None:
        if not isinstance(value, Mapping):
            out.append((path, f"{'.'.join(path)}: must be a mapping"))

    def task_entry(
        value: Any, path: KeyPath, allowed: frozenset[str], level: str
    ) -> None:
        if not keys_of(value, path, allowed, "a task entry"):
            return
        if "settings" in value:
            task_block(value["settings"], (*path, "settings"), level)
        for mode, block in (value.get("modes") or {}).items():
            task_block(
                block, (*path, "modes", str(mode)), "mode" if level == "task" else level
            )
        if "mode" in value and not isinstance(value["mode"], str | None):
            out.append(((*path, "mode"), f"{'.'.join((*path, 'mode'))}: a mode name"))

    def procedure_entry(value: Any, path: KeyPath, allowed: frozenset[str]) -> None:
        if not keys_of(value, path, allowed, "a procedure entry"):
            return
        if "settings" in value:
            flat_block(value["settings"], (*path, "settings"))
        for preset, block in (value.get("presets") or {}).items():
            flat_block(block, (*path, "presets", str(preset)))

    for name, task in (raw.get("tasks") or {}).items():
        task_entry(task, ("tasks", name), TASK_KEYS, "task")
    for name, proc in (raw.get("procedures") or {}).items():
        procedure_entry(proc, ("procedures", name), PROCEDURE_KEYS)
    for section in ("machines", "setups", "subjects", RUN):
        entities_keys, overlays = OWNER_KEYS[section]
        level = _OWNER_LEVEL[section]
        if section == RUN:
            owners: Mapping[str | None, Any] = {None: raw[RUN]} if RUN in raw else {}
        else:
            owners = raw.get(section) or {}
        for name, owner in owners.items():
            path: KeyPath = (section,) if name is None else (section, name)
            if not keys_of(owner, path, entities_keys | overlays, f"{section} entry"):
                continue
            if section == RUN and "settings" in owner:
                core(owner["settings"], (*path, "settings"), level)
            task_keys = RUN_TASK_KEYS if section == RUN else OVERLAY_TASK_KEYS
            proc_keys = RUN_PROCEDURE_KEYS if section == RUN else OVERLAY_PROCEDURE_KEYS
            for t, entry in (owner.get("tasks") or {}).items():
                task_entry(entry, (*path, "tasks", t), task_keys, level)
            for p, entry in (owner.get("procedures") or {}).items():
                procedure_entry(entry, (*path, "procedures", p), proc_keys)
            if section != RUN and "settings" in owner:
                # typed by today's models too; checked here for the core-only rule
                settings = owner["settings"]
                if isinstance(settings, Mapping):
                    for key in sorted(str(k) for k in settings if k not in CORE_KEYS):
                        out.append(
                            (
                                (*path, "settings", key),
                                f"{'.'.join((*path, 'settings', key))}: not a core "
                                f"settings key; a task's or procedure's keys go under "
                                f"{'.'.join(path)}.tasks.<task>.settings or "
                                f".procedures.<name>.settings",
                            )
                        )
    return out


def _envelope(
    block: Mapping[str, Any], path: KeyPath, level: str, out: list[tuple[KeyPath, str]]
) -> None:
    if not block:
        return
    try:
        check_envelope(block)
    except ValueError as exc:
        out.append((path, f"{'.'.join(path)}: {exc}"))
    for key, message in level_problem_keys(block, level):
        out.append(((*path, *key), f"{'.'.join(path)}: {message}"))


# --- resolving -------------------------------------------------------------------


@dataclass
class _Layer:
    """One layer: payload-shaped settings and where each leaf was written."""

    level: Level
    kind: str  # package, config, request
    settings: Mapping[str, Any]
    doc_key: Callable[[KeyPath], KeyPath]
    origin: str | None = None

    def label(self, trace: _Trace) -> Callable[[KeyPath], _Label]:
        def label(leaf: KeyPath) -> _Label:
            key = self.doc_key(leaf)
            if self.kind == "config":
                return trace.config(self.level, key)
            return _Label(
                ValueOrigin(
                    kind=self.kind,  # type: ignore[arg-type]
                    level=self.level,
                    origin=self.origin,
                    key=to_pointer(key),
                )
            )

        return label


def _present(raw: Mapping[str, Any], path: KeyPath) -> tuple[bool, Any]:
    cur: Any = raw
    for key in path:
        if not isinstance(cur, Mapping) or key not in cur:
            return False, None
        cur = cur[key]
    return True, cur


def _task_layer(level: Level, block: Any, prefix: KeyPath, task: str) -> _Layer | None:
    """A task's block (core keys and the task's keys side by side) in payload shape:
    core keys at the top, the task's keys under ``tasks.<task>``."""
    if not block:
        return None
    settings: dict[str, Any] = {}
    own: dict[str, Any] = {}
    for key, value in block.items():
        (settings if key in CORE_KEYS else own)[key] = value
    if own:
        settings["tasks"] = {task: own}

    def doc_key(leaf: KeyPath) -> KeyPath:
        if leaf[:2] == ("tasks", task):
            return (*prefix, *leaf[2:])
        return (*prefix, *leaf)

    return _Layer(level, "config", settings, doc_key)


def _flat_layer(
    level: Level,
    kind: str,
    block: Any,
    prefix: KeyPath,
    procedure: str,
    origin: str | None = None,
) -> _Layer | None:
    """A procedure's flat block, nested at ``procedures.<p>`` as the payload holds it."""
    if not block:
        return None
    return _Layer(
        level,
        kind,
        {"procedures": {procedure: block}},
        lambda leaf: (*prefix, *leaf[2:]),
        origin,
    )


def _plain_layer(
    level: Level, kind: str, block: Any, prefix: KeyPath, origin: str | None = None
) -> _Layer | None:
    if not block:
        return None
    return _Layer(level, kind, block, lambda leaf: (*prefix, *leaf), origin)


def select(
    raw: Mapping[str, Any],
    owners: Sequence[tuple[Level, KeyPath]],
    section: str,
    name: str,
    key: str,
    requested: str | None,
) -> tuple[str | None, KeyPath | None]:
    """Pick a task's mode (or a procedure's preset) before any value is merged.

    ``<section>.<name>.<key>`` in the document, then the same key in each owner's
    overlay, then the request: the latest one given wins. Returns the choice and
    the document path that made it (``None`` for the request or no choice).
    """
    chosen: str | None = None
    where: KeyPath | None = None
    for path in [(section, name, key)] + [
        (*owner, section, name, key) for _, owner in owners
    ]:
        found, value = _present(raw, path)
        if found:
            chosen, where = value, path
    if requested is not None:
        chosen, where = requested, None
    return chosen, where


def resolve_layered(
    config: LayeredConfig,
    request: RunRequest,
    *,
    package_defaults: Mapping[str, Any] | None = None,
    package_modes: Mapping[str, Mapping[str, Any]] | None = None,
    package_presets: Mapping[str, Mapping[str, Any]] | None = None,
    task_version: int | None = None,
    package_versions: Mapping[str, str] | None = None,
    package: str | None = None,
    known_tasks: Iterable[str] = (),
    known_procedures: Iterable[str] = (),
    source: RunSource | None = None,
    resolved_by: str = "local",
    load_reference: ReferenceLoader | None = None,
    claims: ClaimSet | None = None,
) -> Resolution:
    """Resolve one request against a master document by the run's layer order.

    Takes the same arguments as :func:`~.resolve.resolve`, plus ``package_modes``
    (the task package's modes, in the payload shape of ``package_defaults``).
    Returns the same :class:`~.provenance.Resolution`.

    Raises:
        ConfigError: for ``level_overrides`` in the request (``-f`` files reach
            any level instead), and as :func:`~.resolve.resolve`.
        UnknownNameError: a mode or preset chosen in any layer is defined nowhere,
            and as :func:`~.resolve.resolve`.
    """
    doc, raw = config.document, config.raw
    trace = None
    source = source or config.source
    if load_reference is None:
        if config.references is not None:
            load_reference = bundle_reference_loader(config.references)
        elif config.root is not None:
            load_reference = file_reference_loader(config.root)
    claims = claims or config.claims
    claims = claim_set(claims) if claims is None else claims
    if request.level_overrides:
        raise ConfigError(
            "level overrides are not part of the layered model; an -f file sets a "
            "value at any owner instead"
        )

    setup_name = request.setup
    setup_cfg = _pick(doc.setups, setup_name, "setup")
    machine_name = setup_cfg.machine
    machine_cfg = _pick(
        doc.machines, machine_name, f"machine (of setup {setup_name!r})"
    )
    m_path: KeyPath = ("machines", machine_name)
    s_path: KeyPath = ("setups", setup_name)
    owners: list[tuple[Level, KeyPath]] = [("machine", m_path), ("setup", s_path)]
    known = {
        "tasks": set(doc.tasks) | set(known_tasks),
        "procedures": set(doc.procedures) | set(known_procedures),
    }

    task: str | None = None
    procedure: str | None = None
    subject_cfg: Subject | None = None
    version_used: int | None = None
    requires: list[str] = []
    defaults_hash: str | None = None
    layers: list[_Layer | None] = []
    choice: str | None = None
    choice_at: KeyPath | None = None
    pkg_name = request.task or request.procedure or ""
    pkg_origin = f"pkg:{pkg_name}"
    if package is not None:
        dist_version = (package_versions or {}).get(package)
        pkg_origin = (
            f"pkg:{package}=={dist_version}:{pkg_name}"
            if dist_version
            else f"pkg:{package}:{pkg_name}"
        )

    if request.kind == "session":
        assert request.task is not None and request.subject is not None
        task = request.task
        subject_cfg = _pick(doc.subjects, request.subject, "subject")
        owners.append(("subject", ("subjects", request.subject)))
        if known_tasks and task not in known["tasks"]:
            raise UnknownNameError(f"unknown task {task!r}")
        known["tasks"].add(task)
        owners.append(("run", (RUN,)))
        task_cfg = doc.tasks.get(task, Task())
        version_used = _task_version(task, task_cfg, task_version)
        requires = list(task_cfg.requires)
        choice, choice_at = select(raw, owners, "tasks", task, "mode", request.mode)
        defined = set(package_modes or {}) | set(
            get_path(raw, ("tasks", task, "modes")) or {}
        )
        for _, owner in owners:
            defined |= set(get_path(raw, (*owner, "tasks", task, "modes")) or {})
        if choice is not None and choice not in defined:
            at = ".".join(choice_at) if choice_at else "the request"
            raise UnknownNameError(
                f"task {task!r} has no mode {choice!r} (chosen by {at}; "
                f"modes: {sorted(defined)})"
            )
        defaults = _validated_settings(package_defaults, "package defaults")
        t_path: KeyPath = ("tasks", task)
        layers.append(_plain_layer("defaults", "package", defaults, (), pkg_origin))
        layers.append(
            _task_layer(
                "task",
                get_path(raw, (*t_path, "settings")),
                (*t_path, "settings"),
                task,
            )
        )
        if choice is not None:
            pkg_mode = (package_modes or {}).get(choice)
            layers.append(
                _plain_layer("mode", "package", pkg_mode, ("modes", choice), pkg_origin)
            )
            layers.append(
                _task_layer(
                    "mode",
                    get_path(raw, (*t_path, "modes", choice)),
                    (*t_path, "modes", choice),
                    task,
                )
            )
        for level, owner in owners:
            layers.append(
                _plain_layer(
                    level,
                    "config",
                    get_path(raw, (*owner, "settings")),
                    (*owner, "settings"),
                )
            )
            o_task = (*owner, "tasks", task)
            layers.append(
                _task_layer(
                    level,
                    get_path(raw, (*o_task, "settings")),
                    (*o_task, "settings"),
                    task,
                )
            )
            if choice is not None and owner != (RUN,):
                layers.append(
                    _task_layer(
                        level,
                        get_path(raw, (*o_task, "modes", choice)),
                        (*o_task, "modes", choice),
                        task,
                    )
                )
        if defaults is not None:
            defaults_hash = defaults_sha256(defaults)
    elif request.kind == "procedure":
        assert request.procedure is not None
        procedure = request.procedure
        if procedure not in known["procedures"]:
            raise UnknownNameError(
                f"unknown procedure {procedure!r} (defined: {sorted(known['procedures'])})"
            )
        owners.append(("run", (RUN,)))
        proc_cfg = doc.procedures.get(procedure, Procedure())
        requires = list(proc_cfg.requires)
        p_path: KeyPath = ("procedures", procedure)
        choice, choice_at = select(
            raw, owners, "procedures", procedure, "preset", request.preset
        )
        defined = set(package_presets or {}) | set(
            get_path(raw, (*p_path, "presets")) or {}
        )
        for _, owner in owners:
            defined |= set(
                get_path(raw, (*owner, "procedures", procedure, "presets")) or {}
            )
        if choice is not None and choice not in defined:
            at = ".".join(choice_at) if choice_at else "the request"
            raise UnknownNameError(
                f"procedure {procedure!r} has no preset {choice!r} (chosen by {at}; "
                f"presets: {sorted(defined)})"
            )
        layers.append(
            _flat_layer(
                "defaults", "package", package_defaults, (), procedure, pkg_origin
            )
        )
        layers.append(
            _flat_layer(
                "procedure",
                "config",
                get_path(raw, (*p_path, "settings")),
                (*p_path, "settings"),
                procedure,
            )
        )
        if choice is not None:
            layers.append(
                _flat_layer(
                    "preset",
                    "package",
                    (package_presets or {}).get(choice),
                    ("presets", choice),
                    procedure,
                    pkg_origin,
                )
            )
            layers.append(
                _flat_layer(
                    "preset",
                    "config",
                    get_path(raw, (*p_path, "presets", choice)),
                    (*p_path, "presets", choice),
                    procedure,
                )
            )
        for level, owner in owners:
            layers.append(
                _plain_layer(
                    level,
                    "config",
                    get_path(raw, (*owner, "settings")),
                    (*owner, "settings"),
                )
            )
            o_proc = (*owner, "procedures", procedure)
            layers.append(
                _flat_layer(
                    level,
                    "config",
                    get_path(raw, (*o_proc, "settings")),
                    (*o_proc, "settings"),
                    procedure,
                )
            )
            if choice is not None and owner != (RUN,):
                layers.append(
                    _flat_layer(
                        level,
                        "config",
                        get_path(raw, (*o_proc, "presets", choice)),
                        (*o_proc, "presets", choice),
                        procedure,
                    )
                )
        if package_defaults is not None or package_presets is not None:
            defaults_hash = defaults_sha256(
                {"settings": package_defaults or {}, "presets": package_presets or {}}
            )
    else:
        owners.append(("run", (RUN,)))
        for level, owner in owners:
            layers.append(
                _plain_layer(
                    level,
                    "config",
                    get_path(raw, (*owner, "settings")),
                    (*owner, "settings"),
                )
            )
    if request.overrides:
        problems = level_problems(request.overrides, "run")
        if problems:
            raise ConfigError("; ".join(problems))
        layers.append(
            _plain_layer("run", "request", request.overrides, ("overrides",), CLI_SET)
        )

    # every overlay of a taking-part owner names a known task or procedure
    for _, owner in owners:
        for key in ("tasks", "procedures"):
            unknown = sorted(set(get_path(raw, (*owner, key)) or {}) - known[key])
            if unknown:
                raise UnknownNameError(
                    f"{'.'.join(owner)}.{key} names unknown {key} {unknown} "
                    f"(known: {sorted(known[key])})"
                )

    _check_roles(
        setup_name,
        setup_cfg.uses,
        task or procedure or "check",
        requires,
        machine_cfg,
        calibrated=request.kind == "session",
    )

    trace = _Trace(config.sources, config.history, config.line, pkg_origin)
    settings: dict[str, Any] = {}
    settings_label: dict[KeyPath, _Label] = {}
    settings_history: History[_Label] = {}
    for layer in layers:
        if layer is None:
            continue
        deep_merge(
            settings,
            to_jsonable(layer.settings),
            settings_label,
            layer.label(trace),
            inherit="keep",
            history=settings_history,
        )
    if task is not None:
        settings.setdefault("tasks", {}).setdefault(task, {})
    if procedure is not None:
        settings.setdefault("procedures", {}).setdefault(procedure, {})
    claim_errors = [
        str(f) for f in check_settings(settings, claims) if f.severity == "error"
    ]
    if claim_errors:
        raise ConfigError("; ".join(claim_errors))

    devices: dict[str, Any] = {}
    boxes: dict[str, Any] = {}
    inlined: dict[KeyPath, str] = {}
    for role, name in setup_cfg.uses.items():
        if role == BOX_ROLE:
            boxes[name] = machine_cfg.boxes[name].model_dump(
                mode="json", exclude_unset=True
            )
        elif name not in devices:
            devices[name] = _inline_device(
                name,
                machine_cfg.devices[name].model_dump(mode="json", exclude_unset=True),
                load_reference,
                claims,
                inlined,
            )
    services = to_jsonable(machine_cfg.services)
    secrets = sorted(
        set(find_secrets(settings).values())
        | set(find_secrets(devices).values())
        | set(find_secrets(services).values())
    )
    packages = {MSW_IO_DIST: _installed_version(MSW_IO_DIST)}
    used = used_claims(claims, {"devices": devices, "services": services}, settings)
    packages.update({c.owner: c.version for c in used if c.owner and c.version})
    packages.update(package_versions or {})

    session: dict[str, Any] = {}
    if subject_cfg is not None:
        assert request.subject is not None and task is not None
        session = {
            "subject": EntityRef(name=request.subject, id=subject_cfg.id),
            "task": TaskRef(name=task, version=version_used),
            "state": to_jsonable(subject_cfg.state.tasks.get(task, {})),
            "state_revision": subject_cfg.state.revision(),
            "identity": subject_cfg.identity.model_dump(
                mode="json", exclude_unset=True
            ),
        }
    run = ResolvedRun(
        kind=request.kind,
        run_id=request.run_id,
        container=request.container,
        parent_run_id=request.parent_run_id,
        group=request.group,
        source=source,
        resolved_by=resolved_by,
        machine=ResolvedMachine(
            name=machine_name,
            id=machine_cfg.id,
            os=machine_cfg.os,
            paths=machine_cfg.paths,
            services=services,
        ),
        setup=EntityRef(name=setup_name, id=setup_cfg.id),
        mode=choice if request.kind == "session" else None,
        procedure=(
            None if procedure is None else ProcedureRef(name=procedure, preset=choice)
        ),
        checks=request.checks,
        requires=tuple(requires),
        uses=dict(setup_cfg.uses),
        devices=devices,
        boxes=boxes,
        settings=settings,
        secrets_required=tuple(secrets),
        packages=packages,
        defaults_sha256=defaults_hash,
        claims_sha256=run_claims_sha256(used),
        **session,
    ).with_hash()

    rules = _Rules(
        trace=trace,
        settings_label=settings_label,
        settings_history=settings_history,
        inlined=inlined,
        source_id=source.id,
        m_path=m_path,
        s_path=s_path,
        task=task,
        subject=request.subject,
        procedure=procedure,
        task_version_given=task_version is not None,
    )
    entries = {
        to_pointer(path): rules.leaf(path)
        for path, _ in iter_payload_leaves(
            run.model_dump(mode="json", exclude={"provenance"})
        )
    }
    for pointer, leaf in entries.items():
        # written by no file: a model default (an empty ``paths``, no state yet)
        if leaf.origin.kind == "config" and leaf.origin.file is None:
            entries[pointer] = LeafProvenance(
                origin=ValueOrigin(
                    kind="model",
                    level="defaults",
                    origin="model:default",
                    key=leaf.origin.key,
                ),
                overrode=leaf.overrode,
            )
    if choice_at is not None:
        pointer = "/mode" if request.kind == "session" else "/procedure/preset"
        chosen_by: Any = _OWNER_LEVEL.get(choice_at[0], "task" if task else "procedure")
        label = trace.config(chosen_by, choice_at)
        entries[pointer] = LeafProvenance(origin=label.origin, overrode=label.beaten)
    provenance = Provenance(entries)
    run = run.model_copy(update={"provenance": FrozenDict(provenance.winners())})
    return Resolution(run, provenance)


# --- source bundle ---------------------------------------------------------------


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def bundle_entries(
    root: str | Path | None,
    extra_files: Sequence[str | Path] = (),
    *,
    references: Iterable[str] = (),
    source_id: str | None = None,
    only: Iterable[str] | None = None,
) -> list[dict[str, str]]:
    """The source bundle of a tree and ``-f`` files: ``{label, sha256, text}`` per
    file, in load order, then the referenced files (``references``, paths relative
    to the root, labelled by that path). ``text`` is the file's bytes as UTF-8, a
    BOM included, so ``sha256`` of the text is the file's hash.

    ``only`` keeps just the labels named (a per-run bundle).
    """
    base = Path(root) if root is not None else None
    keep = set(only) if only is not None else None
    out: list[dict[str, str]] = []
    for label, path in labelled_files(base, extra_files, source_id):
        if keep is not None and label not in keep:
            continue
        data = path.read_bytes()
        out.append(
            {
                "label": label,
                "sha256": hashlib.sha256(data).hexdigest(),
                "text": data.decode("utf-8"),
            }
        )
    for reference in sorted(set(references)):
        if keep is not None and reference not in keep:
            continue
        assert base is not None
        rel = check_reference(reference)
        data = base.joinpath(*rel.parts).read_bytes()
        out.append(
            {
                "label": reference,
                "sha256": hashlib.sha256(data).hexdigest(),
                "text": data.decode("utf-8"),
            }
        )
    return out


def bundle(
    root: str | Path | None,
    extra_files: Sequence[str | Path] = (),
    **kw: Any,
) -> str:
    """The source bundle as JSON text (:func:`bundle_entries`)."""
    return json.dumps(bundle_entries(root, extra_files, **kw), ensure_ascii=False)


def _is_fragment(label: str, source_id: str | None) -> bool:
    if label.startswith("cli:-f["):
        return True
    bare = label.removeprefix(f"{source_id}:") if source_id else label
    return bare.split("/", 1)[0] in (*SECTIONS, "state") and "/" in bare


def load_bundle(
    data: str | Sequence[Mapping[str, str]],
    *,
    source: RunSource | None = None,
    claims: ClaimSet | None = None,
) -> LayeredConfig:
    """Load a master document from a source bundle, with the bundle's labels.

    A label under a tree directory (``setups/...``, ``state/...``) or a ``-f`` label
    is a fragment; any other label is a referenced file.

    Raises:
        ConfigError: an entry's text does not match its sha256, and as
            :func:`merge_layered`.
    """
    entries = json.loads(data) if isinstance(data, str) else data
    source = source or RunSource()
    fragments: list[tuple[str, Any]] = []
    lines: dict[str, dict[KeyPath, int]] = {}
    hashes: dict[str, str] = {}
    references: dict[str, str] = {}
    for entry in entries:
        label, text = entry["label"], entry["text"]
        if _sha(text) != entry["sha256"]:
            raise ConfigError(f"bundle entry {label}: text does not match its sha256")
        hashes[label] = entry["sha256"]
        if _is_fragment(label, source.id):
            parsed, lines[label] = load_yaml_lines(text.removeprefix("\ufeff"), label)
            fragments.append((label, parsed))
        else:
            references[label] = text
    return merge_layered(
        fragments,
        lines=lines,
        hashes=hashes,
        source=source,
        claims=claims,
        references=references,
    )


def bundle_reference_loader(references: Mapping[str, str]) -> ReferenceLoader:
    """A reference hook reading the bundle's referenced files."""

    def load(reference: str) -> Any:
        check_reference(reference)
        if reference not in references:
            raise UnresolvedReferenceError(
                f"referenced file {reference!r} is not in the bundle"
            )
        text = references[reference].removeprefix("\ufeff")
        if reference.lower().endswith(".json"):
            return _strict_json(text, reference)
        return load_yaml(text, reference)

    return load


def referenced_files(config: LayeredConfig) -> list[str]:
    """The files the document's devices reference (camera configs), as written:
    paths relative to the config root, which a bundle carries beside the fragments."""
    out: set[str] = set()
    for machine in (config.raw.get("machines") or {}).values():
        if not isinstance(machine, Mapping):
            continue
        for keys, section in entity_sections(machine):
            if keys[0] != "devices" or not isinstance(section, Mapping):
                continue
            for name in file_fields(config.claims, machine, keys):
                reference = section.get(name)
                if isinstance(reference, str):
                    out.add(reference)
    return sorted(out)


def contributing_files(resolution: Resolution, config: LayeredConfig) -> set[str]:
    """The labels of every file a resolution needs: each file an origin or a
    replaced value came from (referenced files included), and each file defining a
    task or procedure that an overlay of the run's machine, setup or subject names
    (the resolve checks those names), and the subject's state files (the state
    revision covers all of them)."""
    out: set[str] = set()
    for leaf in resolution.provenance.values():
        for origin in (leaf.origin, *leaf.overrode):
            if origin.file:
                out.add(origin.file)
    run = resolution.run
    owners: list[KeyPath] = [("machines", run.machine.name), ("setups", run.setup.name)]
    if run.subject is not None:
        owners.append(("subjects", run.subject.name))
    named = {
        (key, name)
        for owner in owners
        for key in ("tasks", "procedures")
        for name in get_path(config.raw, (*owner, key)) or {}
    }
    out |= {label for path, label in config.sources.items() if path[:2] in named}
    if run.subject is not None:
        # the state revision covers the subject's whole state, not only this task's
        state = ("subjects", run.subject.name, "state")
        out |= {label for path, label in config.sources.items() if path[:3] == state}
    return out


__all__ = [
    "CORE_KEYS",
    "LayeredConfig",
    "bundle",
    "bundle_entries",
    "bundle_reference_loader",
    "check_layered_fragment",
    "contributing_files",
    "entity_document",
    "load_bundle",
    "load_layered",
    "referenced_files",
    "merge_layered",
    "resolve_layered",
    "select",
    "shape_problems",
    "source_label",
]
