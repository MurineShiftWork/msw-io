"""Resolve a run request against a config document into a ``ResolvedRun``.

Resolution is pure apart from the optional reference hook: it reads no host state, no
host file and no environment, so the same document and request give the same
``ResolvedRun`` on any host. It returns a :class:`~.provenance.Resolution`: the run
and, beside it, the provenance of every payload leaf.

Order of work:

1. Select the setup, its machine and what the request names: for a session the task
   (a task without a site entry resolves from package defaults alone) and the
   subject; for a procedure the procedure and its preset; for a check nothing more.
2. Check, before anything is built, that the setup can serve the run: every role the
   task or procedure requires is filled; each role is filled by an entity of an
   accepted type (the ``box`` role by a box, every other role by a device of a type
   in :data:`~murineshiftwork.config.models.ROLE_DEVICE_TYPES`); for a session,
   every liquid-reward port of the box has a calibrated valve (a calibration
   procedure runs before there is one); and every ``settings.tasks.<t>`` and
   ``settings.procedures.<p>`` block taking part in the run names a known one.
3. Inline the files that selected devices reference: a camera group's backend
   claim names its file fields (:mod:`~murineshiftwork.config.claims`). With the
   claimant installed the payload carries no file references; without it the
   section is opaque and keeps the reference, and bind refuses it.
4. Merge settings by level (:data:`~murineshiftwork.config.run.Level`):

   - session: package defaults < machine < setup < setup `by_task.<task>` < task < mode
     < subject < run;
   - procedure: package defaults < machine < setup < procedure < preset < run;
   - check: machine < setup < run.

   At every level only the running task's ``tasks.<task>`` block, or the running
   procedure's ``procedures.<name>`` block, is kept; one task's or procedure's
   settings never reach another run. ``null`` is a value; the inherit marker keeps
   the level below. A procedure's own settings (``procedures.<p>.settings``, its
   presets and its package defaults) are flat and land at
   ``settings.procedures.<p>``.
5. Collect secret names, package versions and hash; record provenance.

**File references** are relative to the config root, whichever file holds them, so
a one-file config and the same config split over many files inline the same files.
(The layered config of ``layered_resolve`` reads a reference relative to the file
that names it instead, and records it relative to the root.)
They are written with ``/``, never leave the root (``..``, absolute paths, drive
letters, backslashes and symlinks out of the tree are refused) and are never
interpolated: ``${...}`` variables are host facts, expanded at bind.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from msw_plugin_api.sections import ClaimSet
from pydantic import TypeAdapter, ValidationError

from murineshiftwork.config.canonical import sha256_hex
from murineshiftwork.config.claims import (
    check_settings,
    claim_set,
    entity_sections,
    file_fields,
    run_claims_sha256,
    used_claims,
)
from murineshiftwork.config.endpoints import reference_problems
from murineshiftwork.config.errors import (
    ConfigError,
    ConfigValidationError,
    RequirementError,
    UnknownNameError,
    UnresolvedReferenceError,
)
from murineshiftwork.config.frozen import FrozenDict
from murineshiftwork.config.loader import LoadedConfig
from murineshiftwork.config.merge import (
    History,
    KeyPath,
    Replaced,
    deep_merge,
    to_jsonable,
    to_pointer,
)
from murineshiftwork.config.models import (
    BOX_ROLE,
    ROLE_DEVICE_TYPES,
    SCOPED_KEYS,
    ConfigDocument,
    Procedure,
    Settings,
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
from murineshiftwork.config.run import (
    EntityRef,
    Level,
    ProcedureRef,
    ResolvedMachine,
    ResolvedRun,
    RunSource,
    TaskRef,
)
from murineshiftwork.config.settings import BY_TASK, level_problems
from murineshiftwork.config.strict_yaml import (
    load_yaml_lines,
    read_config_text,
)

ReferenceLoader = Callable[[str], Any]
"""Hook that returns the parsed content of a file referenced from the config."""

MSW_IO_DIST = "msw-io"

_DRIVE = re.compile(r"^[A-Za-z]:")
_SETTINGS = TypeAdapter(Settings)
CLI_SET = "cli:--set"
"""Origin of a value from the request's overrides (``--set``, at any level)."""

_REQUEST_FIELDS = frozenset(
    {"kind", "run_id", "container", "parent_run_id", "group", "mode", "checks"}
)
"""Payload fields copied from the request unchanged."""


def check_reference(reference: str, *, parents: bool = False) -> PurePosixPath:
    """Return a file reference as a relative POSIX path, refusing any other form.

    ``parents`` allows ``..`` parts: a reference relative to the file that names it
    (layered config) may climb out of that file's folder; the caller checks where
    it lands.

    Raises:
        UnresolvedReferenceError: for an empty, absolute, drive-lettered,
            backslashed, home-relative, interpolated or (unless ``parents``) ``..``
            reference.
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
    elif ".." in rel.parts and not parents:
        problem = "must stay inside the config root"
    if problem:
        raise UnresolvedReferenceError(f"file reference {reference!r} {problem}")
    return rel


def check_reference_content(
    content: Any, reference: str, lines: Mapping[tuple[str, ...], int] | None = None
) -> None:
    """Refuse a written secret or an endpoint in a referenced file
    (:func:`~murineshiftwork.config.endpoints.reference_problems`), one line each
    with the file and, when known, the line.

    Raises:
        ConfigValidationError: one line per key.
    """
    problems = []
    for path, message in reference_problems(content):
        line = next(
            (
                (lines or {})[path[:n]]
                for n in range(len(path), 0, -1)
                if path[:n] in (lines or {})
            ),
            None,
        )
        where = f"{reference}:{line}" if line else reference
        problems.append(f"{where}: {'.'.join(path)}: {message}")
    if problems:
        raise ConfigValidationError("\n".join(problems))


def parse_reference(text: str, reference: str) -> Any:
    """Parse a referenced file (strict YAML, or strict JSON for ``.json``) and
    check it with :func:`check_reference_content`."""
    if reference.lower().endswith(".json"):
        content = _strict_json(text, reference)
        check_reference_content(content, reference)
        return content
    content, lines = load_yaml_lines(text, reference)
    check_reference_content(content, reference, lines)
    return content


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
        return read_reference_file(base.joinpath(*rel.parts), reference, within=base)

    return load


def secret_roots() -> list[Path]:
    """The directories secrets are read from on this host, symlinks resolved: the
    per-user ``~/.msw-secrets`` and the host file's ``paths.secrets`` when the host
    file sets one. A host file that cannot be read adds nothing here; the run
    reports it where the host file is loaded."""
    from msw_plugin_api.host import host_config_path, load_yaml_mapping
    from msw_plugin_api.interpolate import resolve_path
    from msw_plugin_api.secrets import SECRETS_PATH_VARIABLE, secrets_dir

    roots = [secrets_dir()]
    try:
        location = host_config_path()
        if location.exists:
            paths = load_yaml_mapping(location.path).get("paths") or {}
            if isinstance(paths, Mapping) and isinstance(
                paths.get(SECRETS_PATH_VARIABLE), str
            ):
                roots.append(
                    resolve_path(
                        paths[SECRETS_PATH_VARIABLE],
                        paths,
                        base_dir=location.path.parent,
                    )
                )
    except (RuntimeError, OSError, ValueError, TypeError):
        pass
    return [Path(root).resolve() for root in roots]


def read_reference_file(
    path: Path, reference: str, *, within: Path | None = None
) -> Any:
    """Read a referenced YAML or JSON file at ``path`` (``reference`` as written).

    With ``within``, the file, symlinks followed, must lie inside it. YAML is read
    by the strict loader; ``.json`` files by a JSON parser that refuses duplicate
    keys and non-finite numbers.

    A file under a secrets directory (:func:`secret_roots`) is never read, so no
    reference can inline a secret into a run.

    Raises:
        UnresolvedReferenceError: the file is missing (naming the path looked
            for), not a file, outside ``within`` or in a secrets directory.
    """
    try:
        resolved = path.resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError):
        raise UnresolvedReferenceError(
            f"referenced file {reference!r} not found (looked for {path})"
        ) from None
    if within is not None and not resolved.is_relative_to(within):
        raise UnresolvedReferenceError(
            f"file reference {reference!r} leads outside the config root"
        )
    if any(resolved.is_relative_to(root) for root in secret_roots()):
        raise UnresolvedReferenceError(
            f"file reference {reference!r} points into a secrets directory"
        )
    if not resolved.is_file():
        raise UnresolvedReferenceError(
            f"file reference {reference!r} is not a file ({path})"
        )
    return parse_reference(read_config_text(resolved, reference), reference)


def scope_settings(
    settings: Mapping[str, Any] | None,
    task: str | None = None,
    procedure: str | None = None,
) -> dict[str, Any]:
    """Return settings with only the running task's or procedure's block kept.

    Every other ``tasks.<t>`` and ``procedures.<p>`` block is dropped; with neither
    given (a check run) both keys are. ``by_task`` is always dropped: the resolver
    merges the running task's block as a level of its own.
    """
    settings = settings or {}
    out = {k: v for k, v in settings.items() if k not in SCOPED_KEYS and k != BY_TASK}
    for key, name in (("tasks", task), ("procedures", procedure)):
        block = (settings.get(key) or {}).get(name) if name is not None else None
        if block is not None:
            out[key] = {name: block}
    return out


def defaults_sha256(package_defaults: Mapping[str, Any]) -> str:
    """Return the hash of a package's level-0 defaults, as runs record it.

    The executing host compares this with the hash of its own installed defaults.
    """
    return sha256_hex(to_jsonable(package_defaults))


def resolve(
    config: ConfigDocument | LoadedConfig,
    request: RunRequest,
    *,
    package_defaults: Mapping[str, Any] | None = None,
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
    """Resolve one request into a self-contained, hashed payload and its provenance.

    Args:
        config: the config, either as loaded (with sources, root and source)
            or as a bare document (provenance then has levels and keys but no
            files).
        request: what to run; its ``overrides`` are merged at the run level.
        package_defaults: the lowest level. For a session, the task package's
            settings (the settings envelope); for a procedure, the procedure's
            own flat settings. A check has none.
        package_presets: a procedure's presets from its package; a preset of the
            same name in the config is merged on top of it.
        task_version: the version of the task's trial logic, from the task
            package. A ``version`` in the document's task entry is used when
            this is not given.
        package_versions: distribution name to version of the packages used to
            resolve (the task package); the installed msw-io version is added
            unless given here.
        package: distribution name of the package that supplies
            ``package_defaults``; with its version in ``package_versions`` the
            provenance origin of a default reads ``pkg:<dist>==<version>:<name>``.
        known_tasks: task names known besides the document's (installed task
            packages). When given, a session's task must be one of them or have
            a document entry.
        known_procedures: procedure names known besides the document's. A
            procedure must be one of them or have a document entry.
        source: where the config came from; defaults to the loaded config's.
        resolved_by: ``local`` or the name of the resolving server.
        load_reference: hook that inlines referenced files; defaults to reading
            inside the loaded config's root.
        claims: claims for file fields and the hook and task blocks; the
            loaded config's, or the installed plugins' plus core's for a bare
            document.

    Raises:
        ConfigError: for invalid package defaults, or a task version that
            conflicts with the document.
        UnknownNameError: for an undefined setup, machine, subject, mode, task,
            procedure, preset, entity named in ``uses``, or settings block.
        RequirementError: when a required role is not filled, a role is filled by
            an entity of the wrong type, or (for a session) a liquid-reward port
            of the box has no calibrated valve.
        UnresolvedReferenceError: when a referenced file cannot be inlined.
    """
    if isinstance(config, LoadedConfig):
        doc, sources, history = config.document, config.sources, config.history
        line_of: Callable[[str | None, KeyPath], int | None] = config.line
        source = source or config.source
        if load_reference is None and config.root is not None:
            load_reference = file_reference_loader(config.root)
        claims = claims or config.claims
    else:
        doc, sources, history = config, {}, {}
        line_of = _no_line
    claims = claim_set(claims) if claims is None else claims
    source = source or RunSource()

    setup_name = request.setup
    setup_cfg = _pick(doc.setups, setup_name, "setup")
    machine_name = setup_cfg.machine
    machine_cfg = _pick(
        doc.machines, machine_name, f"machine (of setup {setup_name!r})"
    )
    m_path: KeyPath = ("machines", machine_name)
    s_path: KeyPath = ("setups", setup_name)
    known = {
        "tasks": set(doc.tasks) | set(known_tasks),
        "procedures": set(doc.procedures) | set(known_procedures),
    }

    task: str | None = None
    procedure: str | None = None
    subject_cfg: Subject | None = None
    version_used: int | None = None
    requires: list[str] = []
    levels: list[_Block] = []
    defaults_hash: str | None = None
    machine_level = _Block(
        "machine", "config", machine_cfg.settings, (*m_path, "settings")
    )
    setup_level = _Block("setup", "config", setup_cfg.settings, (*s_path, "settings"))

    if request.kind == "session":
        assert request.task is not None and request.subject is not None
        task = request.task
        subject_cfg = _pick(doc.subjects, request.subject, "subject")
        request.check_state_basis(subject_cfg.state.revision())
        if known_tasks and task not in known["tasks"]:
            raise UnknownNameError(f"unknown task {task!r}")
        known["tasks"].add(task)
        task_cfg = doc.tasks.get(task, Task())
        if request.mode is not None and request.mode not in task_cfg.modes:
            raise UnknownNameError(
                f"task {task!r} has no mode {request.mode!r} "
                f"(modes: {sorted(task_cfg.modes)})"
            )
        version_used = _task_version(task, task_cfg, task_version)
        requires = list(task_cfg.requires)
        defaults = _validated_settings(package_defaults, "package defaults")
        t_path: KeyPath = ("tasks", task)
        scoped = ((setup_cfg.settings or {}).get(BY_TASK) or {}).get(task)
        levels = [
            _Block("defaults", "package", defaults),
            machine_level,
            setup_level,
            # the setup's keys for this task only: still the setup level
            _Block("setup", "config", scoped, (*s_path, "settings", BY_TASK, task)),
            _Block("task", "config", task_cfg.settings, (*t_path, "settings")),
        ]
        if request.mode is not None:
            levels.append(
                _Block(
                    "mode",
                    "config",
                    task_cfg.modes[request.mode],
                    (*t_path, "modes", request.mode),
                )
            )
        levels.append(
            _Block(
                "subject",
                "config",
                subject_cfg.settings,
                ("subjects", request.subject, "settings"),
            )
        )
        if defaults is not None:
            defaults_hash = defaults_sha256(defaults)
    elif request.kind == "procedure":
        assert request.procedure is not None
        procedure = request.procedure
        if procedure not in known["procedures"]:
            raise UnknownNameError(
                f"unknown procedure {procedure!r} "
                f"(defined: {sorted(known['procedures'])})"
            )
        proc_cfg = doc.procedures.get(procedure, Procedure())
        presets = set(proc_cfg.presets) | set(package_presets or {})
        if request.preset is not None and request.preset not in presets:
            raise UnknownNameError(
                f"procedure {procedure!r} has no preset {request.preset!r} "
                f"(presets: {sorted(presets)})"
            )
        requires = list(proc_cfg.requires)
        p_path: KeyPath = ("procedures", procedure)

        def nested(level: Level, kind: _Kind, flat: Any, key: KeyPath) -> _Block:
            block = {"procedures": {procedure: to_jsonable(flat or {})}}
            return _Block(level, kind, block, key, nest_strip=2)

        levels = [
            nested("defaults", "package", package_defaults, ()),
            machine_level,
            setup_level,
            nested("procedure", "config", proc_cfg.settings, (*p_path, "settings")),
        ]
        preset = request.preset
        if preset is not None and preset in (package_presets or {}):
            flat = (package_presets or {})[preset]
            levels.append(nested("preset", "package", flat, ("presets", preset)))
        if preset is not None and preset in proc_cfg.presets:
            levels.append(
                nested(
                    "preset",
                    "config",
                    proc_cfg.presets[preset],
                    (*p_path, "presets", preset),
                )
            )
        if package_defaults is not None or package_presets is not None:
            defaults_hash = defaults_sha256(
                {"settings": package_defaults or {}, "presets": package_presets or {}}
            )
    else:
        levels = [machine_level, setup_level]
    levels.append(_Block("run", "request", request.overrides, ("overrides",)))
    # config levels were checked when the document loaded; a run's values here
    for block in levels:
        if block.kind == "request" and block.settings:
            problems = level_problems(block.settings, block.level)
            if problems:
                raise ConfigError("; ".join(problems))

    _check_roles(
        setup_name,
        setup_cfg.uses,
        task or procedure or "check",
        requires,
        machine_cfg,
        calibrated=request.kind == "session",
    )
    _check_scoped_blocks(levels, known)

    # --- settings by level -----------------------------------------------------
    name = task or procedure or ""
    pkg_origin = f"pkg:{name}"
    if package is not None:
        dist_version = (package_versions or {}).get(package)
        pkg_origin = (
            f"pkg:{package}=={dist_version}:{name}"
            if dist_version
            else (f"pkg:{package}:{name}")
        )
    trace = _Trace(sources, history, line_of, pkg_origin)
    settings: dict[str, Any] = {}
    settings_label: dict[KeyPath, _Label] = {}
    settings_history: History[_Label] = {}
    for block in levels:
        deep_merge(
            settings,
            to_jsonable(scope_settings(block.settings, task, procedure)),
            settings_label,
            block.labeller(trace),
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

    # --- entities --------------------------------------------------------------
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
        config_schema_minor=getattr(config, "schema_minor", 0),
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
        mode=request.mode,
        procedure=(
            None
            if procedure is None
            else ProcedureRef(name=procedure, preset=request.preset)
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
    provenance = Provenance(
        {
            to_pointer(path): rules.leaf(path)
            for path, _ in iter_payload_leaves(
                run.model_dump(mode="json", exclude={"provenance"})
            )
        }
    )
    run = run.model_copy(update={"provenance": FrozenDict(provenance.winners())})
    return Resolution(run, provenance)


def _no_line(label: str | None, path: KeyPath) -> int | None:
    return None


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


# --- provenance ------------------------------------------------------------------

_Kind = Literal["package", "config", "request"]


@dataclass(frozen=True)
class _Label:
    """The origin of a merged settings leaf, with the earlier files of its level it
    replaced (newest first)."""

    origin: ValueOrigin
    beaten: tuple[ValueOrigin, ...] = ()


class _Trace:
    """Looks up where a document value was written: file label and replaced files."""

    def __init__(
        self,
        sources: Mapping[KeyPath, str],
        history: Mapping[KeyPath, list[Replaced[str]]],
        line_of: Callable[[str | None, KeyPath], int | None],
        package_origin: str,
    ) -> None:
        self.sources = sources
        self.history = history
        self.line_of = line_of
        self.package_origin = package_origin

    def file(self, doc_key: KeyPath) -> str | None:
        """Return the file that wrote ``doc_key``, or the nearest one above it."""
        for n in range(len(doc_key), 0, -1):
            label = self.sources.get(doc_key[:n])
            if label is not None:
                return label
        return None

    def config(self, level: Level, doc_key: KeyPath) -> _Label:
        """Return the label of a config value with the earlier files it replaced."""
        beaten = tuple(
            self.from_file(level, r.label, r.path, r.value)
            for r in self.history.get(doc_key, [])
        )
        return _Label(self.from_file(level, self.file(doc_key), doc_key), beaten)

    def from_file(
        self, level: Level, file: str | None, doc_key: KeyPath, value: Any = None
    ) -> ValueOrigin:
        """Return the origin of a value written at ``doc_key`` in ``file``."""
        return ValueOrigin(
            kind="config",
            level=level,
            origin=file,
            file=file,
            key=to_pointer(doc_key),
            line=self.line_of(file, doc_key),
            value=value,
        )


@dataclass
class _Block:
    """One level's settings and how a leaf of it maps back to where it was written.

    ``key_prefix`` is the key path of ``settings`` in what supplied it (the config
    document, the package defaults or the request). ``nest_strip`` drops that many
    leading keys of a leaf first: a procedure's flat settings are merged nested
    under ``procedures.<name>``.
    """

    level: Level
    kind: _Kind
    settings: Mapping[str, Any] | None
    key_prefix: KeyPath = ()
    nest_strip: int = 0

    def labeller(self, trace: _Trace) -> Callable[[KeyPath], _Label]:
        def label(leaf: KeyPath) -> _Label:
            key = (*self.key_prefix, *leaf[self.nest_strip :])
            if self.kind == "config":
                return trace.config(self.level, key)
            label = trace.package_origin if self.kind == "package" else CLI_SET
            origin = ValueOrigin(
                kind=self.kind, level=self.level, origin=label, key=to_pointer(key)
            )
            return _Label(origin)

        return label


@dataclass
class _Rules:
    """Gives each payload leaf its provenance, by the part of the payload it is in."""

    trace: _Trace
    settings_label: Mapping[KeyPath, _Label]
    settings_history: Mapping[KeyPath, list[Replaced[_Label]]]
    inlined: Mapping[KeyPath, str]
    source_id: str | None
    m_path: KeyPath
    s_path: KeyPath
    task: str | None
    subject: str | None
    procedure: str | None
    task_version_given: bool
    namespace_at: KeyPath | None = None
    namespace_under: tuple[KeyPath, Any] | None = None
    namespace_file: str | None = None

    def leaf(self, path: KeyPath) -> LeafProvenance:
        head, rest = path[0], path[1:]
        subject = ("subjects", str(self.subject))
        if head == "settings":
            return self._settings(rest)
        if head == "namespace":
            return self._namespace(rest)
        if head in _REQUEST_FIELDS:
            return _from_request(path)
        if head in ("devices", "boxes"):
            return self._entity(head, rest)
        if head == "machine":
            if rest == ("name",):
                return self._config("setup", (*self.s_path, "machine"))
            return self._config("machine", (*self.m_path, *rest))
        if head in ("setup", "subject", "task") and rest == ("name",):
            return _from_request((head,))
        if head == "setup":
            return self._config("setup", (*self.s_path, *rest))
        if head == "uses":
            return self._config("setup", (*self.s_path, "uses", *rest))
        if self.subject is not None:
            if head == "subject" and rest:
                return self._config("subject", (*subject, *rest))
            if head == "identity":
                return self._config("subject", (*subject, "identity", *rest))
            if head == "state":
                key = (*subject, "state", "tasks", str(self.task), *rest)
                return self._config("state", key)
        if head == "task" and rest == ("version",):
            if self.task_version_given:
                return LeafProvenance(
                    origin=ValueOrigin(
                        kind="package",
                        level="defaults",
                        origin=self.trace.package_origin,
                    )
                )
            return self._config("task", ("tasks", str(self.task), "version"))
        if head == "procedure" and rest:
            return _from_request(("procedure" if rest == ("name",) else "preset",))
        if head == "requires" and self.procedure is not None:
            key = ("procedures", self.procedure, "requires", *rest)
            return self._config("procedure", key)
        if head == "requires" and self.task is not None:
            return self._config("task", ("tasks", self.task, "requires", *rest))
        return _from_resolver()

    def _namespace(self, rest: KeyPath) -> LeafProvenance:
        """The reference comes from the level that set it (the setup's replaces the
        machine's, which is then listed as replaced); the content from the spec
        file, if it is one; the rest the resolver made."""
        at = self.namespace_at
        if rest == ("ref",) and at is not None:
            level: Level = "setup" if at[0] == "setups" else "machine"
            label = self.trace.config(level, at)
            overrode = list(label.beaten)
            if self.namespace_under is not None:
                under, value = self.namespace_under
                older = self.trace.config("machine", under)
                overrode.append(older.origin.model_copy(update={"value": value}))
                overrode += older.beaten
            return LeafProvenance(origin=label.origin, overrode=tuple(overrode))
        if rest[:1] == ("content",) and self.namespace_file is not None:
            file = self.namespace_file
            if self.source_id and not Path(file).is_absolute():
                file = f"{self.source_id}:{file}"
            origin = ValueOrigin(
                kind="config",
                level="setup" if at and at[0] == "setups" else "machine",
                origin=file,
                file=file,
                key=to_pointer(rest[1:]),
            )
            return LeafProvenance(origin=origin)
        return _from_resolver()

    def _settings(self, rest: KeyPath) -> LeafProvenance:
        label = self.settings_label.get(rest)
        if label is None:
            return _from_resolver()
        overrode = list(label.beaten)
        for replaced in self.settings_history.get(rest, []):
            older = replaced.label
            overrode.append(older.origin.model_copy(update={"value": replaced.value}))
            overrode += older.beaten
        return LeafProvenance(origin=label.origin, overrode=tuple(overrode))

    def _entity(self, head: str, rest: KeyPath) -> LeafProvenance:
        for prefix, reference in self.inlined.items():
            if head != "devices" or rest[: len(prefix)] != prefix:
                continue
            tail = rest[len(prefix) :]
            if tail[:1] == ("content",):
                file = f"{self.source_id}:{reference}" if self.source_id else reference
                origin = ValueOrigin(
                    kind="config",
                    level="machine",
                    origin=file,
                    file=file,
                    key=to_pointer(tail[1:]),
                )
                return LeafProvenance(origin=origin)
            if tail == ("file",):
                return self._config("machine", (*self.m_path, head, *prefix))
            return _from_resolver()
        return self._config("machine", (*self.m_path, head, *rest))

    def _config(self, level: Level, doc_key: KeyPath) -> LeafProvenance:
        label = self.trace.config(level, doc_key)
        return LeafProvenance(origin=label.origin, overrode=label.beaten)


def _from_request(path: KeyPath) -> LeafProvenance:
    return LeafProvenance(
        origin=ValueOrigin(
            kind="request", level="run", origin="request", key=to_pointer(path)
        )
    )


def _from_resolver() -> LeafProvenance:
    return LeafProvenance(origin=ValueOrigin(kind="resolver"))


# --- checks ----------------------------------------------------------------------


def _check_roles(
    setup: str,
    uses: Mapping[str, str],
    what: str,
    requires: Iterable[str],
    machine: Any,
    *,
    calibrated: bool,
) -> None:
    missing = [role for role in requires if role not in uses]
    if missing:
        raise RequirementError(
            f"{what!r} requires roles {missing} that setup {setup!r} does not "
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
            if calibrated and ports:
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


def _check_scoped_blocks(
    levels: Iterable[_Block], known: Mapping[str, set[str]]
) -> None:
    for block in levels:
        if block.nest_strip:
            continue
        scoped = sorted(set((block.settings or {}).get(BY_TASK) or {}) - known["tasks"])
        if scoped:
            raise UnknownNameError(
                f"{'.'.join(block.key_prefix)}: settings.{BY_TASK} names unknown "
                f"tasks {scoped} (known: {sorted(known['tasks'])})"
            )
        for key in SCOPED_KEYS:
            unknown = sorted(set((block.settings or {}).get(key) or {}) - known[key])
            if unknown:
                where = (
                    ".".join(block.key_prefix)
                    if block.kind == "config"
                    else f"the {block.level} level"
                )
                raise UnknownNameError(
                    f"{where}: settings.{key} names unknown {key} {unknown} "
                    f"(known: {sorted(known[key])})"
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


ReferenceLocator = Callable[[KeyPath, str], tuple[str, ReferenceLoader]]
"""Hook for a layered config: from a device field's key path (``devices``, the
device, the field) and the reference as written, the reference as recorded and the
loader that reads it (references relative to the file that names them)."""


def _inline_device(
    name: str,
    spec: dict[str, Any],
    load_reference: ReferenceLoader | None,
    claims: ClaimSet,
    inlined: dict[KeyPath, str],
    locate: ReferenceLocator | None = None,
) -> dict[str, Any]:
    machine = {"devices": {name: spec}}
    for keys, section in list(entity_sections(machine)):
        if keys[0] != "devices" or not isinstance(section, dict):
            continue
        for field_name in file_fields(claims, machine, keys):
            reference = section.get(field_name)
            if reference is None:
                continue
            where = ".".join((*keys[1:], field_name))
            if not isinstance(reference, str):
                raise UnresolvedReferenceError(
                    f"device {where}: must be a file reference, found "
                    f"{type(reference).__name__}"
                )
            loader = load_reference
            if locate is not None:
                reference, loader = locate((*keys, field_name), reference)
            else:
                check_reference(reference)
            if loader is None:
                raise UnresolvedReferenceError(
                    f"device {where} references {reference!r}, and no reference "
                    "loader is available to inline it"
                )
            try:
                content = to_jsonable(loader(reference))
            except (TypeError, ValueError) as exc:
                if isinstance(exc, ConfigError):
                    raise
                raise UnresolvedReferenceError(f"{reference}: {exc}") from exc
            if not isinstance(content, dict):
                raise UnresolvedReferenceError(
                    f"device {where}: referenced file {reference!r} holds "
                    f"{type(content).__name__}, expected a mapping"
                )
            check_reference_content(content, reference)
            section[field_name] = {
                "file": reference,
                "content_sha256": sha256_hex(content),
                "content": content,
            }
            inlined[(*keys[1:], field_name)] = reference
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
