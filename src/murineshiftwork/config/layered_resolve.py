"""Resolve one run from a master document (:mod:`.layered`) by the run's level order.

**Selection.** The request names the setup (its ``machine`` gives the machine, which
must be the host's when the caller passes it), the subject, the task and mode, or
the procedure and preset. Those names select the entries and, within the selected
owners' overlays, the blocks of this task or procedure. Nothing else in the document
takes part.

**Layers** for task ``t`` in mode ``m``, lowest first::

    package defaults[t]
    tasks.t.settings
    package mode m             < tasks.t.modes.m
    machine settings           < machine's tasks.t.settings < machine's tasks.t.modes.m
    setup settings             < setup's tasks.t.settings   < setup's tasks.t.modes.m
    subject settings           < subject's tasks.t.settings < subject's tasks.t.modes.m
    run.settings               < run.tasks.t.settings       < run.tasks.t.modes.m
    -ts (the request's overrides)

Machine and setup beat the task and its modes; the subject beats the setup; the
run's ``-f`` section beats every config level, and ``-ts`` beats everything. A
procedure ``p`` with preset ``r`` takes the same shape: package defaults,
``procedures.p.settings``, the package preset, ``procedures.p.presets.r``, then each
owner's ``settings``, ``procedures.p.settings`` and ``procedures.p.presets.r``. A
check run takes the owners' ``settings`` only. Any level may set any key; an
essential parameter that replaced a value written in a file or on the command line
is reported (:attr:`~.provenance.Resolution.overrides`).

**Mode and preset** are chosen before any value is merged: ``tasks.t.mode`` in the
definition or in any selected owner's overlay, the latest level winning (``mode:
null`` clears an earlier choice), and the request's mode (``-m``) over all of them.
The chosen mode must be defined by the package or by a ``modes`` block of a level
taking part in the run.

**Requires and version** of the task or procedure: the package's are resolve inputs
(``package_requires``, ``task_version``), below the definition's, and any selected
owner's overlay may replace them, the latest level winning. The version in force
must equal the package's when both are given.

**Provenance.** Every payload leaf has one origin: a file and line, ``pkg:...``,
``cli:--set``, ``request``, or ``model:default`` for a value written by no file (an
empty ``paths``, a task's state before its first run). A key is shown as written in
its file (an overlay's ``tasks.t.settings.x``, not its place under the owner).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from msw_plugin_api.sections import ClaimSet

from murineshiftwork.config.claims import (
    check_settings,
    claim_set,
    run_claims_sha256,
    used_claims,
)
from murineshiftwork.config.errors import (
    ConfigError,
    RequirementError,
    UnknownNameError,
    UnresolvedReferenceError,
)
from murineshiftwork.config.frozen import FrozenDict
from murineshiftwork.config.layered import (
    CORE_KEYS,
    OWNER_LEVEL,
    RESERVED_TASK_KEYS,
    RUN,
    LayeredConfig,
    bundle_reference_loader,
    is_measured,
    naming_file,
    reference_target,
)
from murineshiftwork.config.merge import (
    History,
    KeyPath,
    deep_merge,
    get_path,
    to_jsonable,
    to_pointer,
)
from murineshiftwork.config.models import BOX_ROLE, check_subject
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
    _Trace,
    _validated_settings,
    defaults_sha256,
    file_reference_loader,
    find_secrets,
    read_reference_file,
)
from murineshiftwork.config.run import (
    EntityRef,
    Level,
    ProcedureRef,
    ResolvedMachine,
    ResolvedNamespace,
    ResolvedRun,
    RunSource,
    TaskRef,
    Translation,
)
from murineshiftwork.namespace.in_use import Namespace


class _WrittenTrace(_Trace):
    """A trace that shows each key as written in its file."""

    def __init__(self, config: LayeredConfig, package_origin: str) -> None:
        super().__init__(config.sources, config.history, config.line, package_origin)
        self.written_key = config.written_key

    def from_file(
        self, level: Level, file: str | None, doc_key: KeyPath, value: Any = None
    ) -> ValueOrigin:
        return ValueOrigin(
            kind="config",
            level=level,
            origin=file,
            file=file,
            key=to_pointer(self.written_key(file, doc_key)),
            line=self.line_of(file, doc_key),
            value=value,
        )


class _Layer:
    """One layer: payload-shaped settings and where each leaf was written."""

    def __init__(
        self,
        level: Level,
        kind: str,
        settings: Mapping[str, Any],
        doc_key: Any,
        origin: str | None = None,
    ) -> None:
        self.level, self.kind, self.settings = level, kind, settings
        self.doc_key, self.origin = doc_key, origin

    def label(self, trace: _Trace) -> Any:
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


def _present(raw: Mapping[str, Any], path: KeyPath) -> tuple[bool, Any]:
    cur: Any = raw
    for key in path:
        if not isinstance(cur, Mapping) or key not in cur:
            return False, None
        cur = cur[key]
    return True, cur


def select(
    raw: Mapping[str, Any],
    owners: Sequence[tuple[Level, KeyPath]],
    section: str,
    name: str,
    key: str,
    requested: str | None = None,
) -> tuple[Any, KeyPath | None]:
    """The latest value of ``<section>.<name>.<key>``: the definition's, then each
    owner's overlay in level order, then ``requested`` (the request's) over all.

    Returns the value and the document path that set it (``None`` for the request
    or when nothing set it).
    """
    chosen: Any = None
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


def check_reserved_keys(
    task: str,
    package_defaults: Mapping[str, Any] | None,
    package_modes: Mapping[str, Mapping[str, Any]] | None,
) -> None:
    """Refuse a task key of the package that uses a core key's name
    (:data:`~.layered.RESERVED_TASK_KEYS`).

    Raises:
        ConfigError: naming the key and where the package sets it.
    """
    blocks = [("defaults", package_defaults)] + [
        (f"mode {m}", block) for m, block in (package_modes or {}).items()
    ]
    for where, block in blocks:
        own = get_path(block or {}, ("tasks", task)) or {}
        clash = sorted(str(k) for k in own if k in RESERVED_TASK_KEYS)
        if clash:
            raise ConfigError(
                f"task {task!r}: package {where} sets task keys {clash}, which are "
                "reserved for core settings; rename them in the task package"
            )


def _reference_locator(
    config: LayeredConfig, machine: str, load_reference: ReferenceLoader | None
) -> Any:
    """The ``locate`` hook of :func:`_inline_device` for ``machine``'s devices: a
    reference is relative to the file that names it (:func:`reference_target`)."""

    def locate(keys: KeyPath, reference: str) -> tuple[str, Any]:
        path = ("machines", machine, *keys)
        recorded, target = reference_target(config, path, reference)
        named_in = naming_file(config, path) or "the config"
        if target is None:
            loader = load_reference
            if loader is None:
                return recorded, None

            def load(ref: str) -> Any:
                try:
                    return loader(ref)
                except UnresolvedReferenceError as exc:
                    raise UnresolvedReferenceError(
                        f"{exc}; named in {named_in}"
                    ) from exc

            return recorded, load

        def load_file(ref: str) -> Any:
            try:
                return read_reference_file(target, reference)
            except UnresolvedReferenceError as exc:
                raise UnresolvedReferenceError(f"{exc}; named in {named_in}") from exc

        return recorded, load_file

    return locate


@dataclass(frozen=True)
class NamespaceChoice:
    """The namespace a run uses and where the config named it.

    Attributes:
        namespace: the checked spec.
        ref: the reference as written.
        at: the key path that named it (``setups.<s>.namespace`` or
            ``machines.<m>.namespace``).
        under: the machine's key path and reference when the setup's replaced it.
        file: the spec file as recorded, for a file reference.
    """

    namespace: Namespace
    ref: str
    at: KeyPath
    under: tuple[KeyPath, str] | None = None
    file: str | None = None

    def resolved(self) -> ResolvedNamespace:
        """The payload's record of it, content included."""
        return ResolvedNamespace(
            ref=self.ref,
            **self.namespace.record(),
            content=dict(self.namespace.content),
        )

    def describe(self) -> str:
        """One line: name, version, reference, where it was named, sha256."""
        where = ".".join(self.at)
        return (
            f"{self.namespace.label} ({self.ref!r} from {where}, "
            f"{self.namespace.source}, sha256 {self.namespace.sha256[:12]})"
        )


def run_namespace(
    config: LayeredConfig,
    setup: str,
    *,
    load_reference: ReferenceLoader | None = None,
    builtins: Mapping[str, Any] | None = None,
) -> NamespaceChoice:
    """The namespace a run of ``setup`` uses: ``setups.<setup>.namespace``, else its
    machine's ``machines.<m>.namespace``; a later ``-f`` file or request fragment
    replaces either. Never a default: a run must name one.

    Args:
        config: the loaded document.
        setup: the run's setup.
        load_reference: reads a spec file named in a tree file (relative to the
            root); the tree's, the bundle's or the reference root's by default.
        builtins: built-in reference to spec content carried with the run (a
            bundle's), used instead of this package's spec.

    Raises:
        ConfigError: neither names one, or the reference or spec cannot be used;
            one line.
    """
    setup_cfg = _pick(config.document.setups, setup, "setup")
    machine = setup_cfg.machine
    m_at: KeyPath = ("machines", machine, "namespace")
    s_at: KeyPath = ("setups", setup, "namespace")
    m_ref = get_path(config.raw, m_at)
    s_ref = get_path(config.raw, s_at)
    if s_ref is None and m_ref is None:
        raise ConfigError(
            f"setup {setup!r} and machine {machine!r} name no namespace; set "
            f"setups.{setup}.namespace or machines.{machine}.namespace (built-in: msw)"
        )
    at, ref = (s_at, s_ref) if s_ref is not None else (m_at, m_ref)
    under = (m_at, m_ref) if s_ref is not None and m_ref is not None else None
    return _load_at(config, at, ref, under, load_reference, builtins)


def owner_namespace(
    config: LayeredConfig,
    section: str,
    name: str,
    *,
    load_reference: ReferenceLoader | None = None,
    builtins: Mapping[str, Any] | None = None,
) -> NamespaceChoice | None:
    """The namespace one machine or setup names itself (``machines.<name>`` or
    ``setups.<name>``), or ``None``; for commands that run nothing and have no
    setup (checks of the tree's subjects).

    Raises:
        ConfigError: the reference or spec cannot be used; one line.
    """
    at: KeyPath = (section, name, "namespace")
    ref = get_path(config.raw, at)
    if ref is None:
        return None
    return _load_at(config, at, ref, None, load_reference, builtins)


def _load_at(
    config: LayeredConfig,
    at: KeyPath,
    ref: str,
    under: tuple[KeyPath, str] | None,
    load_reference: ReferenceLoader | None,
    builtins: Mapping[str, Any] | None,
) -> NamespaceChoice:
    from murineshiftwork.namespace.in_use import (
        NamespaceError,
        is_file_reference,
        load_namespace,
    )

    if load_reference is None:
        load_reference = _default_loader(config)
    file: str | None = None
    read = None
    if is_file_reference(ref):
        recorded, target = reference_target(config, at, ref)
        file = recorded
        named_in = naming_file(config, at) or "the config"

        def read(_: str) -> Any:
            try:
                if target is not None:
                    return read_reference_file(target, ref)
                if load_reference is None:
                    raise UnresolvedReferenceError(
                        f"no reference loader to read {recorded!r}"
                    )
                return load_reference(recorded)
            except UnresolvedReferenceError as exc:
                raise NamespaceError(f"{exc}; named in {named_in}") from None

    try:
        namespace = load_namespace(ref, read=read, recorded=file, builtins=builtins)
    except NamespaceError as exc:
        raise ConfigError(f"{'.'.join(at)}: {exc}") from None
    return NamespaceChoice(namespace, ref, at, under, file)


def _default_loader(config: LayeredConfig) -> ReferenceLoader | None:
    if config.references is not None:
        return bundle_reference_loader(config.references)
    if config.root is not None:
        return file_reference_loader(config.root)
    if config.reference_root is not None:
        return file_reference_loader(config.reference_root)
    return None


def resolve_layered(
    config: LayeredConfig,
    request: RunRequest,
    *,
    package_defaults: Mapping[str, Any] | None = None,
    package_modes: Mapping[str, Mapping[str, Any]] | None = None,
    package_presets: Mapping[str, Mapping[str, Any]] | None = None,
    package_requires: Sequence[str] | None = None,
    task_version: int | None = None,
    package_versions: Mapping[str, str] | None = None,
    package: str | None = None,
    known_tasks: Iterable[str] = (),
    known_procedures: Iterable[str] = (),
    machine: str | None = None,
    source: RunSource | None = None,
    resolved_by: str = "local",
    load_reference: ReferenceLoader | None = None,
    claims: ClaimSet | None = None,
    namespaces: Mapping[str, Any] | None = None,
    translation: Translation | None = None,
) -> Resolution:
    """Resolve one request against a master document by the run's level order.

    Args:
        config: the loaded master document.
        request: what to run.
        package_defaults: the task package's settings (payload shape), or a
            procedure's flat keys.
        package_modes: the task package's modes, in the shape of
            ``package_defaults``.
        package_presets: the procedure package's presets (flat keys).
        package_requires: the roles the package requires, below the config's.
        task_version: the task package's version; the config's must equal it.
        package_versions: distribution versions recorded in the run.
        package: the distribution of the task package, for provenance labels.
        known_tasks: tasks known without a definition (installed packages).
        known_procedures: procedures known without a definition.
        machine: the host's machine name; the setup's machine must equal it.
        source: the config source recorded in the run (the config's by default).
        resolved_by: who resolved the run.
        load_reference: reads referenced files named in tree files (as paths
            relative to the root); from the bundle, the tree or the config's
            ``reference_root`` when not given. A reference is relative to the file
            that names it; one in an ``-f`` file is read from beside that file.
        claims: the claims to check with; the config's by default.
        namespaces: built-in namespace reference to spec content carried with
            the run (a bundle's); see :func:`run_namespace`.
        translation: the alias table and map the task's settings are translated
            with (:meth:`Translation.of`); recorded in the run, the alias table's
            hash inside the payload hash.

    Returns:
        The run and its provenance; :attr:`~.provenance.Resolution.overrides` lists
        the essential overrides.

    Raises:
        ConfigError: a package task key with a reserved name, or a config version
            that is not the package's.
        StaleStateError: the request's ``state_basis`` is not the revision of the
            subject's state in force.
        UnknownNameError: an unknown setup, machine, subject, task, procedure,
            mode or preset, or an overlay naming an unknown task or procedure.
        RequirementError: the setup does not fill a required role, or the host's
            machine is not the setup's.
    """
    doc, raw = config.document, config.raw
    source = source or config.source
    if load_reference is None:
        load_reference = _default_loader(config)
    claims = claims or config.claims
    claims = claim_set(claims) if claims is None else claims

    setup_name = request.setup
    setup_cfg = _pick(doc.setups, setup_name, "setup")
    machine_name = setup_cfg.machine
    if machine is not None and machine != machine_name:
        raise RequirementError(
            f"setup {setup_name!r} belongs to machine {machine_name!r}; this host is "
            f"machine {machine!r}"
        )
    machine_cfg = _pick(
        doc.machines, machine_name, f"machine (of setup {setup_name!r})"
    )
    ns = run_namespace(
        config, setup_name, load_reference=load_reference, builtins=namespaces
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
    subject_cfg = None
    layers: list[_Layer | None] = []
    choice: str | None = None
    choice_at: KeyPath | None = None
    defaults_hash: str | None = None
    entry: KeyPath | None = None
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
        try:
            check_subject(request.subject, subject_cfg, ns.namespace)
        except ValueError as exc:
            raise ConfigError(str(exc)) from None
        request.check_state_basis(subject_cfg.state.revision())
        owners += [("subject", ("subjects", request.subject)), ("run", (RUN,))]
        if known_tasks and task not in known["tasks"]:
            raise UnknownNameError(f"unknown task {task!r}")
        known["tasks"].add(task)
        check_reserved_keys(task, package_defaults, package_modes)
        entry = ("tasks", task)
        choice, choice_at = select(raw, owners, "tasks", task, "mode", request.mode)
        _check_defined(
            raw, owners, entry, "modes", package_modes, choice, choice_at, "mode"
        )
        defaults = _validated_settings(package_defaults, "package defaults")
        layers.append(_plain_layer("defaults", "package", defaults, (), pkg_origin))
        layers.append(
            _task_layer(
                "task", get_path(raw, (*entry, "settings")), (*entry, "settings"), task
            )
        )
        if choice is not None:
            pkg_mode = (package_modes or {}).get(choice)
            layers.append(
                _plain_layer("mode", "package", pkg_mode, ("modes", choice), pkg_origin)
            )
            mode_at = (*entry, "modes", choice)
            layers.append(_task_layer("mode", get_path(raw, mode_at), mode_at, task))
        for level, owner in owners:
            layers.append(_owner_settings(raw, level, owner))
            o_task = (*owner, "tasks", task)
            layers.append(
                _task_layer(
                    level,
                    get_path(raw, (*o_task, "settings")),
                    (*o_task, "settings"),
                    task,
                )
            )
            if choice is not None:
                at = (*o_task, "modes", choice)
                layers.append(_task_layer(level, get_path(raw, at), at, task))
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
        entry = ("procedures", procedure)
        choice, choice_at = select(
            raw, owners, "procedures", procedure, "preset", request.preset
        )
        _check_defined(
            raw, owners, entry, "presets", package_presets, choice, choice_at, "preset"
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
                get_path(raw, (*entry, "settings")),
                (*entry, "settings"),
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
            at = (*entry, "presets", choice)
            layers.append(
                _flat_layer("preset", "config", get_path(raw, at), at, procedure)
            )
        for level, owner in owners:
            layers.append(_owner_settings(raw, level, owner))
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
            if choice is not None:
                at = (*o_proc, "presets", choice)
                layers.append(
                    _flat_layer(level, "config", get_path(raw, at), at, procedure)
                )
        if package_defaults is not None or package_presets is not None:
            defaults_hash = defaults_sha256(
                {"settings": package_defaults or {}, "presets": package_presets or {}}
            )
    else:
        owners.append(("run", (RUN,)))
        for level, owner in owners:
            layers.append(_owner_settings(raw, level, owner))
    if request.overrides:
        layers.append(
            _plain_layer("run", "request", request.overrides, ("overrides",), CLI_SET)
        )

    # every overlay of a selected owner names a known task or procedure
    for _, owner in owners:
        for key in ("tasks", "procedures"):
            unknown = sorted(set(get_path(raw, (*owner, key)) or {}) - known[key])
            if unknown:
                raise UnknownNameError(
                    f"{'.'.join(owner)}.{key} names unknown {key} {unknown} "
                    f"(known: {sorted(known[key])})"
                )

    requires: list[str] = list(package_requires or [])
    requires_at: KeyPath | None = None
    version_used: int | None = task_version
    if entry is not None:
        value, requires_where = select(raw, owners, entry[0], entry[1], "requires")
        if value is not None:
            requires, requires_at = list(value), requires_where
        if task is not None:
            config_version, version_at = select(raw, owners, "tasks", task, "version")
            if config_version is not None:
                if task_version is not None and config_version != task_version:
                    where = ".".join(version_at or ())
                    raise ConfigError(
                        f"task {task!r}: the config declares version {config_version} "
                        f"({where}), the task package {task_version}"
                    )
                version_used = config_version
    _check_roles(
        setup_name,
        setup_cfg.uses,
        task or procedure or "check",
        requires,
        machine_cfg,
        calibrated=request.kind == "session",
    )

    trace = _WrittenTrace(config, pkg_origin)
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
                locate=_reference_locator(config, machine_name, load_reference),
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
        config_schema_minor=config.schema_minor,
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
        namespace=ns.resolved(),
        aliases_sha256=translation.aliases_sha256 if translation else None,
        map_sha256=translation.map_sha256 if translation else None,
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
        namespace_at=ns.at,
        namespace_under=ns.under,
        namespace_file=ns.file,
    )
    entries = {
        to_pointer(path): rules.leaf(path)
        for path, _ in iter_payload_leaves(
            run.model_dump(mode="json", exclude={"provenance"})
        )
    }
    if "/requires" in entries and entry is not None:
        entries["/requires"] = _chosen(
            trace,
            requires_at,
            "procedure" if procedure else "task",
            pkg_origin if package_requires is not None else None,
        )
    if task is not None and "/task/version" in entries and task_version is None:
        _, version_at = select(raw, owners, "tasks", task, "version")
        entries["/task/version"] = _chosen(trace, version_at, "task", None)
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
        entries[pointer] = _chosen(
            trace, choice_at, "task" if task else "procedure", pkg_origin
        )
    provenance = Provenance(entries)
    run = run.model_copy(update={"provenance": FrozenDict(provenance.winners())})
    state_source = (
        config.state_sources.get(request.subject) if request.subject else None
    )
    return Resolution(run, provenance, state_source)


def _owner_settings(raw: Mapping[str, Any], level: Level, owner: KeyPath) -> Any:
    return _plain_layer(
        level, "config", get_path(raw, (*owner, "settings")), (*owner, "settings")
    )


def _check_defined(
    raw: Mapping[str, Any],
    owners: Sequence[tuple[Level, KeyPath]],
    entry: KeyPath,
    blocks: str,
    package_blocks: Mapping[str, Any] | None,
    choice: str | None,
    choice_at: KeyPath | None,
    what: str,
) -> None:
    if choice is None:
        return
    defined = set(package_blocks or {}) | set(get_path(raw, (*entry, blocks)) or {})
    for _, owner in owners:
        defined |= set(get_path(raw, (*owner, *entry, blocks)) or {})
    if choice not in defined:
        at = ".".join(choice_at) if choice_at else "the request"
        raise UnknownNameError(
            f"{entry[0][:-1]} {entry[1]!r} has no {what} {choice!r} (chosen by {at}; "
            f"{blocks}: {sorted(defined)})"
        )


def _chosen(
    trace: _Trace, at: KeyPath | None, default_level: Level, pkg_origin: str | None
) -> LeafProvenance:
    """Provenance of a value one level chose whole (mode, preset, requires,
    version): the document path that set it, else the package when it gave one,
    else the model's default."""
    if at is None:
        if pkg_origin is None:
            return LeafProvenance(
                origin=ValueOrigin(
                    kind="model", level="defaults", origin="model:default"
                )
            )
        return LeafProvenance(
            origin=ValueOrigin(kind="package", level="defaults", origin=pkg_origin)
        )
    level: Any = OWNER_LEVEL.get(at[0], default_level)
    label = trace.config(level, at)
    return LeafProvenance(origin=label.origin, overrode=label.beaten)


def contributing_files(resolution: Resolution, config: LayeredConfig) -> set[str]:
    """The labels of every file a run needs, for a per-run bundle.

    Provenance alone is not enough. The set holds each file an origin or a replaced
    value came from (referenced files included); each file defining a task or
    procedure that a selected owner's overlay names (the resolve checks those
    names); and every file holding the subject's measured state (the state
    revision covers all of the subject's state, not only this task's).
    """
    out: set[str] = set()
    for leaf in resolution.provenance.values():
        for origin in (leaf.origin, *leaf.overrode):
            if origin.file:
                out.add(origin.file)
    run = resolution.run
    owners: list[KeyPath] = [
        ("machines", run.machine.name),
        ("setups", run.setup.name),
        (RUN,),
    ]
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
        subject = ("subjects", run.subject.name)
        out |= {
            label
            for path, label in config.sources.items()
            if path[:2] == subject and is_measured(path)
        }
    return out


__all__ = [
    "NamespaceChoice",
    "check_reserved_keys",
    "contributing_files",
    "owner_namespace",
    "resolve_layered",
    "run_namespace",
    "select",
]
