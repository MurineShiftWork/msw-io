"""Look into a config tree: collect every problem, explain a value, list the keys.

The CLI, a server and tests call these; none of them prints.

- :func:`load_tree` loads like :func:`~murineshiftwork.config.loader.load_config`
  but collects: every file is parsed and checked, the document is validated from
  the files that parsed, and each problem is an :class:`Issue` with file and line.
- :func:`validate_tree` adds the runs: each request is resolved and its error
  collected, so a matrix of setups, subjects and tasks is one call.
- :func:`overlay` is the resolution with its provenance; :func:`explain` follows
  one leaf through the levels (:class:`KeyTrace`).
- :func:`key_catalogue` is the one table of "which keys where": the typed settings
  envelope, the device models and every installed claim, each key with its type,
  default, allowed levels and claimant. :func:`template` renders part of it.

The models are the source of the catalogue; nothing here keeps its own list.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, get_args

import yaml
from msw_plugin_api.sections import CORE_OWNER, ClaimSet
from pydantic import BaseModel, ValidationError

from murineshiftwork.config.claims import ClaimFinding, check_document, claim_set
from murineshiftwork.config.errors import (
    ConfigError,
    ConfigSyntaxError,
    RequirementError,
    SchemaVersionError,
    UnknownNameError,
    UnresolvedReferenceError,
)
from murineshiftwork.config.loader import (
    LoadedConfig,
    _drop_orphan_state,
    check_fragment,
    level_issues,
    locate,
    merge_fragments,
    setup_findings,
    source_label,
    tree_files,
)
from murineshiftwork.config.merge import KeyPath, deep_merge, to_jsonable, to_pointer
from murineshiftwork.config.models import ConfigDocument, Device
from murineshiftwork.config.provenance import (
    Resolution,
    ValueOrigin,
    payload_leaves,
)
from murineshiftwork.config.request import RunRequest
from murineshiftwork.config.resolve import resolve
from murineshiftwork.config.run import ResolvedRun, RunSource
from murineshiftwork.config.settings import (
    BY_TASK,
    BY_TASK_LEVELS,
    HOOK_ENABLED_LEVELS,
    SettingsEnvelope,
    allowed_levels,
)
from murineshiftwork.config.strict_yaml import load_yaml_lines, read_config_text

Severity = Literal["error", "warning"]


@dataclass(frozen=True)
class Issue:
    """One problem found in a tree or a run.

    Attributes:
        severity: ``error`` refuses the tree or the run; ``warning`` is reported.
        code: ``syntax``, ``schema-version``, ``fragment``, ``unknown-key``,
            ``level-not-allowed``, ``invalid``, ``claim-conflict``,
            ``claim-invalid``, ``unclaimed``, ``entry-point``, ``unknown-name``,
            ``requirement``, ``reference`` or ``resolve``.
        pointer: JSON pointer in the document (``""`` for a whole file or run).
        file: the file label it was found in, when known.
        line: 1-based line in that file, when known.
        claimant: ``owner version (entry point)`` of the claim involved.
        message: what is wrong.
    """

    severity: Severity
    code: str
    pointer: str
    message: str
    file: str | None = None
    line: int | None = None
    claimant: str | None = None

    def __str__(self) -> str:
        where = self.file or ""
        if where and self.line:
            where += f":{self.line}"
        at = f" ({where})" if where else ""
        return f"{self.severity}: {self.pointer or '/'}: {self.message}{at}"


# --- load and validate --------------------------------------------------------------


def load_tree(
    root: str | Path,
    extra_files: Sequence[str | Path] = (),
    *,
    source: RunSource | None = None,
    claims: ClaimSet | None = None,
) -> tuple[LoadedConfig | None, list[Issue]]:
    """Load a tree and collect every problem instead of stopping at the first.

    Returns:
        The loaded config, or ``None`` when any error was found, and the issues
        (the loaded config's warnings included).
    """
    root = Path(root)
    source = source or RunSource()
    labelled = [(source_label(p, root, source.id), p) for p in tree_files(root)]
    labelled += [
        (f"cli:-f[{i}]:{Path(extra).name}", Path(extra))
        for i, extra in enumerate(extra_files)
    ]
    issues: list[Issue] = []
    fragments: list[tuple[str, Any]] = []
    lines: dict[str, dict[KeyPath, int]] = {}
    for label, path in labelled:
        try:
            data, lines[label] = load_yaml_lines(read_config_text(path, label), label)
            check_fragment(data, label)
        except ConfigSyntaxError as exc:
            issues.append(Issue("error", "syntax", "", _strip(exc, label), label))
            continue
        except SchemaVersionError as exc:
            issues.append(
                Issue("error", "schema-version", "", _strip(exc, label), label)
            )
            continue
        except (ConfigError, OSError) as exc:
            issues.append(Issue("error", "fragment", "", _strip(exc, label), label))
            continue
        fragments.append((label, data))

    claims = claim_set(claims)
    fragments, orphans = _drop_orphan_state(fragments, root, source.id)
    issues += _document_issues(fragments, lines, claims)
    if any(i.severity == "error" for i in issues):
        return None, issues
    loaded = merge_fragments(
        fragments, root=root, source=source, lines=lines, claims=claims
    )
    loaded.warnings += orphans
    issues += [_from_finding(f, None) for f in orphans]
    return loaded, issues


def validate_tree(
    config: LoadedConfig | str | Path,
    *,
    requests: Iterable[RunRequest] = (),
    claims: ClaimSet | None = None,
    extra_files: Sequence[str | Path] = (),
    source: RunSource | None = None,
    **resolve_kw: Any,
) -> list[Issue]:
    """Collect the tree's issues and those of resolving each request.

    ``config`` is a loaded config (its warnings are reported) or a tree root.
    ``resolve_kw`` go to every :func:`~murineshiftwork.config.resolve.resolve`.
    """
    if isinstance(config, LoadedConfig):
        loaded: LoadedConfig | None = config
        issues = [_from_finding(f, config) for f in config.warnings]
    else:
        loaded, issues = load_tree(config, extra_files, source=source, claims=claims)
    if loaded is None:
        return issues
    for request in requests:
        try:
            resolve(loaded, request, claims=claims, **resolve_kw)
        except ConfigError as exc:
            issues.append(
                Issue("error", _resolve_code(exc), "", f"{_describe(request)}: {exc}")
            )
    return issues


def _strip(exc: Exception, label: str) -> str:
    text = str(exc)
    return text[len(label) + 2 :] if text.startswith(f"{label}: ") else text


def _document_issues(
    fragments: list[tuple[str, Any]],
    lines: Mapping[str, Mapping[KeyPath, int]],
    claims: ClaimSet,
) -> list[Issue]:
    raw: dict[str, Any] = {}
    sources: dict[KeyPath, str] = {}
    issues: list[Issue] = []
    for label, data in fragments:
        try:
            body = to_jsonable(check_fragment(data, label))
        except (TypeError, ValueError) as exc:
            issues.append(Issue("error", "fragment", "", _strip(exc, label), label))
            continue
        deep_merge(raw, body, sources, label, inherit="drop")
    if issues:
        return issues

    def located(path: KeyPath) -> tuple[str | None, int | None]:
        return locate(sources, lambda f, k: (lines.get(f) or {}).get(k), path)

    issues += [
        Issue("error", "level-not-allowed", to_pointer(path), message, file, line)
        for path, message, file, line in level_issues(raw, sources, lines)
    ]
    try:
        ConfigDocument.model_validate(raw)
    except ValidationError as exc:
        for error in exc.errors():
            if "cannot be set at level" in str(error["msg"]):
                continue  # collected from the raw data above
            path = tuple(str(p) for p in error["loc"])
            issues += _validation_issues(path, error, located)
        return issues
    for finding in check_document(raw, claims) + setup_findings(raw):
        path = tuple(finding.where.split("."))
        file, line = located(path)
        issues.append(_from_finding(finding, None, file, line))
    return issues


def _validation_issues(
    path: KeyPath, error: Mapping[str, Any], located: Any
) -> list[Issue]:
    message = str(error["msg"]).removeprefix("Value error, ")
    code = "unknown-key" if error["type"] == "extra_forbidden" else "invalid"
    file, line = located(path)
    return [Issue("error", code, to_pointer(path), message, file, line)]


def _from_finding(
    finding: ClaimFinding,
    config: LoadedConfig | None,
    file: str | None = None,
    line: int | None = None,
) -> Issue:
    if config is not None and file is None and finding.where.startswith("machines."):
        file, line = locate(
            config.sources, config.line, tuple(finding.where.split("."))
        )
    pointer = (
        "" if finding.code == "entry-point" else to_pointer(finding.where.split("."))
    )
    return Issue(
        finding.severity,
        finding.code or "claim",
        pointer,
        finding.message,
        file,
        line,
        finding.claimant,
    )


def _resolve_code(exc: ConfigError) -> str:
    for kind, code in (
        (UnknownNameError, "unknown-name"),
        (RequirementError, "requirement"),
        (UnresolvedReferenceError, "reference"),
    ):
        if isinstance(exc, kind):
            return code
    return "resolve"


def _describe(request: RunRequest) -> str:
    parts = [request.kind, f"setup={request.setup}"]
    for name in ("subject", "task", "mode", "procedure", "preset"):
        value = getattr(request, name, None)
        if value:
            parts.append(f"{name}={value}")
    return " ".join(parts)


# --- overlay and explain ------------------------------------------------------------


def overlay(config: LoadedConfig, request: RunRequest, **resolve_kw: Any) -> Resolution:
    """The resolved run with the provenance of every leaf."""
    return resolve(config, request, **resolve_kw)


@dataclass(frozen=True)
class KeyTrace:
    """One leaf of a run, followed through the levels.

    Attributes:
        pointer: JSON pointer of the leaf in the run.
        value: its value.
        winner: where the value came from.
        overrode: the values it replaced, highest level first.
        spec: the catalogue row of the key, when it has one.
    """

    pointer: str
    value: Any
    winner: ValueOrigin
    overrode: tuple[ValueOrigin, ...]
    spec: KeySpec | None = None


def explain(
    config: LoadedConfig,
    request: RunRequest,
    pointer: str,
    *,
    claims: ClaimSet | None = None,
    **resolve_kw: Any,
) -> list[KeyTrace]:
    """Follow ``pointer`` (a leaf, or a subtree: every leaf below it) in a run.

    Raises:
        ConfigError: when the run has no value at or below ``pointer``.
    """
    run, provenance = resolve(config, request, claims=claims, **resolve_kw)
    values = payload_leaves(run)
    found = provenance.for_prefix(pointer)
    if not found:
        raise ConfigError(f"the run has no value at {pointer!r}")
    catalogue = key_catalogue(claims or config.claims)
    return [
        KeyTrace(
            key,
            values.get(key),
            leaf.origin,
            tuple(leaf.overrode),
            spec_for(key, catalogue),
        )
        for key, leaf in found.items()
    ]


# --- which keys where ---------------------------------------------------------------


@dataclass(frozen=True)
class KeySpec:
    """One row of "which keys where".

    Attributes:
        pointer: pattern of the key, ``*`` for any name; a camera backend's keys
            carry its filters (``/devices/*[type=cameras]/groups/*[backend=rce]``).
        type: JSON schema type (``integer``, ``string``, ``object``, ...).
        default: the model default, ``None`` when unset.
        levels: config levels the key may be set at; empty for entity keys.
        claimant: ``core`` or the claiming package and version.
        description: one line, from the model.
        enum: the allowed values, when the key is an enumeration.
    """

    pointer: str
    type: str
    default: Any = None
    levels: tuple[str, ...] = ()
    claimant: str = CORE_OWNER
    description: str = ""
    enum: tuple[Any, ...] = field(default=())


def key_catalogue(claims: ClaimSet | None = None) -> list[KeySpec]:
    """Every key core and the installed plugins define, with where it may be set."""
    claims = claim_set(claims)
    rows = list(_settings_rows())
    rows += _device_rows()
    for claim in claims.claims:
        if claim.owner == CORE_OWNER:
            continue
        schema = getattr(claim.model, "model_json_schema", None)
        if not callable(schema):
            continue
        prefix = "/" + claim.path.replace(".", "/")
        if claim.path.split(".")[0] in ("devices", "services"):
            prefix = "/machines/*" + prefix
        levels = tuple(sorted(claim.levels or ()))
        for pointer, spec in _walk(schema(), prefix):
            rows.append(
                _row(pointer, spec, levels, f"{claim.owner} {claim.version}".strip())
            )
    return sorted(rows, key=lambda r: r.pointer)


def spec_for(pointer: str, catalogue: Iterable[KeySpec]) -> KeySpec | None:
    """The catalogue row whose pattern matches a concrete pointer."""
    parts = pointer.split("/")
    for row in catalogue:
        pattern = [re.sub(r"\[.*\]$", "", p) for p in row.pointer.split("/")]
        if len(pattern) == len(parts) and all(
            p in ("*", q) for p, q in zip(pattern, parts, strict=True)
        ):
            return row
    return None


def _settings_rows() -> Iterator[KeySpec]:
    for pointer, spec in _walk(SettingsEnvelope.model_json_schema(), "/settings"):
        path = tuple(p for p in pointer.split("/")[2:])
        if path[0] == BY_TASK:
            # a setup's block for one task: the inner key's rules, at the setup only
            inner = path[2:]
            allowed = (
                set(BY_TASK_LEVELS) & set(allowed_levels(inner))
                if inner
                else set(BY_TASK_LEVELS)
            )
            yield _row(pointer, spec, tuple(sorted(allowed)), CORE_OWNER)
            continue
        allowed = set(allowed_levels(path))
        if path[0] == "hooks" and path[-1] == "enabled":
            allowed |= HOOK_ENABLED_LEVELS  # a subject or run may switch a hook
        levels = tuple(sorted(allowed))
        yield _row(pointer, spec, levels, CORE_OWNER)


def _device_rows() -> list[KeySpec]:
    rows = []
    union = get_args(get_args(Device)[0])
    for model in union:
        name = get_args(model.model_fields["type"].annotation)[0]
        prefix = f"/machines/*/devices/*[type={name}]"
        for pointer, spec in _walk(model.model_json_schema(), prefix):
            if pointer.endswith("/type"):
                continue
            rows.append(_row(pointer, spec, (), CORE_OWNER))
    return rows


def _row(
    pointer: str, spec: Mapping[str, Any], levels: tuple[str, ...], who: str
) -> KeySpec:
    return KeySpec(
        pointer=pointer,
        type=_type_of(spec),
        default=spec.get("default"),
        levels=levels,
        claimant=who,
        description=str(spec.get("description", "")).split("\n")[0],
        enum=_enum_of(spec),
    )


def _enum_of(spec: Mapping[str, Any]) -> tuple[Any, ...]:
    """The allowed values; for "one value or a list of them", the single value's."""
    if "enum" in spec:
        return tuple(spec["enum"])
    for option in spec.get("anyOf", ()):
        if "enum" in option:
            return tuple(option["enum"])
    return ()


def _walk(
    schema: Mapping[str, Any], prefix: str
) -> Iterator[tuple[str, Mapping[str, Any]]]:
    defs = schema.get("$defs", {})

    def deref(node: Mapping[str, Any]) -> Mapping[str, Any]:
        while "$ref" in node:
            node = {
                **defs[node["$ref"].rsplit("/", 1)[-1]],
                **{k: v for k, v in node.items() if k != "$ref"},
            }
        options = [o for o in node.get("anyOf", ()) if o.get("type") != "null"]
        if len(options) == 1:
            merged = {k: v for k, v in node.items() if k != "anyOf"}
            return deref({**options[0], **merged})
        return node

    def go(node: Mapping[str, Any], at: str) -> Iterator[tuple[str, Mapping[str, Any]]]:
        node = deref(node)
        props = node.get("properties")
        extra = node.get("additionalProperties")
        if props:
            for key, sub in props.items():
                yield from go(sub, f"{at}/{key}")
            if isinstance(extra, Mapping) and extra:
                yield from go(extra, f"{at}/*")
        elif node.get("type") == "object" and isinstance(extra, Mapping) and extra:
            yield from go(extra, f"{at}/*")
        elif node.get("type") == "array" and "properties" in deref(
            node.get("items", {})
        ):
            yield from go(node["items"], f"{at}/*")
        else:
            yield at, node

    yield from go(schema, prefix)


def _type_of(spec: Mapping[str, Any]) -> str:
    if "enum" in spec:
        return "enum"
    if "type" in spec:
        return str(spec["type"])
    options = [o.get("type", "object") for o in spec.get("anyOf", ())]
    return " | ".join(str(o) for o in options) or "any"


# --- templates ----------------------------------------------------------------------

TemplateFormat = Literal["yaml", "json", "schema"]


def template(
    section: str = "settings",
    *,
    level: str | None = None,
    values: Mapping[str, Any] | None = None,
    provenance: Mapping[str, Any] | None = None,
    claims: ClaimSet | None = None,
    fmt: TemplateFormat = "yaml",
) -> str:
    """Render the keys under ``section`` (a catalogue pointer prefix, dotted).

    Args:
        section: ``settings``, ``settings.barcode``, ``machines.*.devices`` ...
        level: keep only keys that may be set at this level.
        values: a resolved run's data (``run.model_dump(mode="json")``); its
            values replace the defaults where a key has one.
        provenance: the run's provenance (pointer to origin); with ``yaml``,
            each value gets a comment naming its level and file.
        claims: as for :func:`key_catalogue`.
        fmt: ``yaml`` or ``json`` for a filled skeleton, ``schema`` for the rows.
    """
    prefix = "/" + section.replace(".", "/")
    rows = [
        r
        for r in key_catalogue(claims)
        if (r.pointer + "/").startswith(prefix + "/")
        and (level is None or not r.levels or level in r.levels)
    ]
    if fmt == "schema":
        return json.dumps([r.__dict__ for r in rows], indent=2, default=str)
    leaves = payload_values(values) if values is not None else {}
    tree: dict[str, Any] = {}
    notes: dict[str, str] = {}
    for row in rows:
        concrete = [k for k in leaves if spec_for(k, [row]) is row] or [row.pointer]
        for pointer in concrete:
            value = leaves.get(pointer, row.default)
            _set(tree, pointer[len(prefix) :].strip("/").split("/"), value)
            origin = (provenance or {}).get(pointer)
            if origin is not None:
                notes[pointer[len(prefix) :]] = _note(origin)
    if fmt == "json":
        return json.dumps(tree, indent=2, sort_keys=True)
    text = yaml.safe_dump(tree, sort_keys=True, default_flow_style=False)
    if notes:
        text += "".join(f"# {k}: {v}\n" for k, v in sorted(notes.items()))
    return text


def payload_values(data: Mapping[str, Any]) -> dict[str, Any]:
    """JSON pointer to value for every leaf of run data."""
    from murineshiftwork.config.provenance import iter_payload_leaves

    return {to_pointer(p): v for p, v in iter_payload_leaves(data)}


def _set(tree: dict[str, Any], keys: list[str], value: Any) -> None:
    node = tree
    for key in keys[:-1]:
        node = node.setdefault(key, {})
        if not isinstance(node, dict):
            return
    node[keys[-1]] = value


def _note(origin: Any) -> str:
    data = origin.model_dump() if isinstance(origin, BaseModel) else dict(origin)
    where = data.get("file") or data.get("origin") or data.get("kind")
    line = data.get("line")
    return f"{data.get('level')} {where}{f':{line}' if line else ''}"


# --- what an edit changes -----------------------------------------------------------

DiffStatus = Literal["same", "changed", "now-refused", "now-resolves", "refused"]
_NOT_COMPARED = frozenset({"/payload_sha256"})


@dataclass(frozen=True)
class LeafChange:
    """One leaf of a run that an edit changed; ``None`` on a side without it."""

    pointer: str
    before: Any
    after: Any


@dataclass(frozen=True)
class RunDiff:
    """One run before and after an edit.

    Attributes:
        request: the run, described (kind, setup, subject, task, mode ...).
        status: ``same``; ``changed`` (see ``changes``); ``now-refused`` or
            ``now-resolves`` when the edit broke or fixed it; ``refused`` on both
            sides.
        changes: the leaves that differ, by pointer.
        error: the refusal, on the side that refused.
    """

    request: str
    status: DiffStatus
    changes: tuple[LeafChange, ...] = ()
    error: str = ""


def diff_runs(
    requests: Iterable[RunRequest],
    before: Any,
    after: Any,
) -> list[RunDiff]:
    """Resolve each request with ``before`` and ``after`` and compare the runs.

    ``before`` and ``after`` are either loaded configs (resolved with defaults) or
    callables ``request -> ResolvedRun`` that may raise
    :class:`~murineshiftwork.config.errors.ConfigError` (the CLI passes callables
    that add the task packages' defaults). Run ids are taken from the request, so
    two resolutions of one request differ only where the configs do.
    """
    out = []
    for request in requests:
        runs: list[ResolvedRun | None] = []
        errors: list[str] = []
        for side in (before, after):
            try:
                run = side(request) if callable(side) else resolve(side, request).run
            except ConfigError as exc:
                runs.append(None)
                errors.append(str(exc))
            else:
                runs.append(run)
                errors.append("")
        name = _describe(request)
        first, second = runs
        if first is None and second is None:
            out.append(RunDiff(name, "refused", error=errors[1]))
        elif first is None:
            out.append(RunDiff(name, "now-resolves", error=errors[0]))
        elif second is None:
            out.append(RunDiff(name, "now-refused", error=errors[1]))
        else:
            changes = _leaf_changes(payload_leaves(first), payload_leaves(second))
            out.append(RunDiff(name, "changed" if changes else "same", changes))
    return out


def _leaf_changes(a: Mapping[str, Any], b: Mapping[str, Any]) -> tuple[LeafChange, ...]:
    return tuple(
        LeafChange(key, a.get(key), b.get(key))
        for key in sorted((set(a) | set(b)) - _NOT_COMPARED)
        if a.get(key, _MISSING) != b.get(key, _MISSING)
    )


_MISSING = object()
