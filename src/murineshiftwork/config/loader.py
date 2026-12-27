"""Load config fragments into one document, with the source file of every value.

A config tree is a directory whose files are fragments of one document. They are
read in a fixed order (``machines/``, ``setups/``, ``tasks/``, ``procedures/``,
``subjects/``, ``state/``, each sorted by file name, then the extra files in the
order given) and merged by key path, the last file winning. ``state/`` holds what
msw writes: subject state (``state/<subject>.yaml``, rooted at ``subjects:``) and
valve calibrations (``state/machines.<machine>.yaml``, rooted at ``machines:``), read
last so that the written values win. Any file may hold any
section; the directories only fix the order, so one file holding everything and the
same content split over many files give the same document.

Every file is parsed by the strict YAML loader (:mod:`.strict_yaml`) and must declare
``schema_version: 3`` at the top. A file without it, or with another version, is
refused before anything is merged, so a tree never mixes versions. Between files,
``null`` is a value and the inherit marker ``<inherit>`` removes what earlier files
set (:mod:`.merge`).

The host file (``~/.msw-machine.yaml``) is never loaded here: it holds host facts
and secret definitions, which the executing host applies when it binds a run. Its
shape (top-level ``machine``, ``server``, ``secrets`` or ``policy``) is refused as a
config fragment.

Source labels are paths relative to the config root, prefixed ``<source id>:`` when
the source has an id, so two checkouts of the same revision in different places give
the same provenance. A file given on the command line (``-f``) is labelled
``cli:-f[<n>]:<name>`` wherever it lies: it is part of the run, not of the config, and
its location is a fact of the host.

Besides the merged document, the loader keeps what a later explanation needs: the
line of every key in every file (``lines``), what each later file replaced
(``history``) and every merge event in order (``events``: a leaf set, an inherit
marker that kept nothing, an inherit marker that cleared an earlier value).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from msw_plugin_api.sections import ClaimSet
from pydantic import ValidationError

from murineshiftwork.config.claims import ClaimFinding, check_document, claim_set
from murineshiftwork.config.errors import (
    ConfigError,
    ConfigValidationError,
    SchemaVersionError,
)
from murineshiftwork.config.merge import (
    History,
    KeyPath,
    MergeEvent,
    deep_merge,
    to_jsonable,
)
from murineshiftwork.config.models import SCHEMA_VERSION, SECTIONS, ConfigDocument
from murineshiftwork.config.run import RunSource
from murineshiftwork.config.settings import level_problem_keys
from murineshiftwork.config.strict_yaml import load_yaml_lines, read_config_text

FRAGMENT_SUFFIXES = (".yaml", ".yml")
HOST_FILE_KEYS = frozenset({"machine", "server", "secrets", "policy", "paths"})
"""Top-level keys of the host file; a fragment carrying one is refused."""

TREE_DIRS = (*SECTIONS, "state")
"""Directories of a config tree, in load order."""


@dataclass
class LoadedConfig:
    """A merged config document together with where each value came from.

    Attributes:
        document: the validated document.
        sources: source label for every leaf of the merged document, by key path;
            keys are strings (a YAML key ``1`` is ``"1"``) and include the section
            (``("setups", "a", "machine")``).
        root: config root; referenced files (camera configs) are read relative to
            it. ``None`` for fragments that did not come from a directory.
        source: where the config came from, as given by the caller; revision
            and dirty state are never derived here.
        files: source labels in the order they were merged.
        history: for a leaf that a later file replaced, the replaced values,
            newest first, each with its key path and file label.
        events: every set, inherit and clear of the merge, in merge order.
        lines: ``(file label, key path)`` to the 1-based line of that key in
            that file, for files read from disk.
        claims: the claims the tree was checked with; resolve takes file fields
            and run-time checks from the same set.
        warnings: sections no installed package claims, and unusable claim
            entry points; reported, not refused.
    """

    document: ConfigDocument
    sources: dict[KeyPath, str] = field(default_factory=dict)
    root: Path | None = None
    source: RunSource = field(default_factory=RunSource)
    files: list[str] = field(default_factory=list)
    history: History[str] = field(default_factory=dict)
    events: list[MergeEvent[str]] = field(default_factory=list)
    lines: dict[tuple[str, KeyPath], int] = field(default_factory=dict)
    claims: ClaimSet = field(default_factory=ClaimSet)
    warnings: list[ClaimFinding] = field(default_factory=list)

    def line(self, label: str | None, path: KeyPath) -> int | None:
        """Return the line where ``label`` wrote ``path``, or the nearest key above
        it (a list item has no line of its own); ``None`` when unknown."""
        if label is None:
            return None
        for n in range(len(path), 0, -1):
            found = self.lines.get((label, path[:n]))
            if found is not None:
                return found
        return None


def check_fragment(fragment: Any, label: str) -> dict[str, Any]:
    """Return a fragment's sections after checking its schema version and keys.

    Raises:
        SchemaVersionError: when ``schema_version`` is missing or not the integer 3.
        ConfigError: when the fragment is not a mapping, looks like a host file, or
            has an unknown top-level key.
    """
    if fragment is None:
        fragment = {}
    if not isinstance(fragment, Mapping):
        raise ConfigError(f"{label}: a config file must be a mapping")
    version = fragment.get("schema_version")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise SchemaVersionError(
            f"{label}: schema_version is {version!r}, this loader reads "
            f"{SCHEMA_VERSION} only; migrate the config before loading it"
        )
    body = {k: v for k, v in fragment.items() if k != "schema_version"}
    host_keys = sorted(str(k) for k in body if k in HOST_FILE_KEYS)
    if host_keys:
        raise ConfigError(
            f"{label}: top-level keys {host_keys} belong to the host file, which "
            "the executing host applies at bind; it is not a config fragment"
        )
    unknown = sorted(str(k) for k in body if k not in SECTIONS)
    if unknown:
        raise ConfigError(
            f"{label}: unknown top-level keys {unknown}; allowed: {list(SECTIONS)}"
        )
    return body


def merge_fragments(
    fragments: Iterable[tuple[str, Any]],
    *,
    root: Path | None = None,
    source: RunSource | None = None,
    lines: Mapping[str, Mapping[KeyPath, int]] | None = None,
    claims: ClaimSet | None = None,
) -> LoadedConfig:
    """Merge already-parsed fragments in order, the last one winning per key path.

    Args:
        fragments: ``(source label, parsed fragment)`` pairs, lowest priority first.
        lines: per source label, the line of each key path in that fragment.
        root: config root recorded on the result, for inlining referenced files.
        source: where the fragments came from, recorded on the result.
        claims: claims to check plugin sections with; the installed plugins'
            plus core's when not given (:func:`~murineshiftwork.config.claims.claim_set`).

    Raises:
        SchemaVersionError: when any fragment is not schema version 3; nothing is
            merged in that case.
        ConfigError: for a fragment that is not a mapping, has unknown sections,
            or holds a value with no JSON form.
        ConfigValidationError: when the merged document does not validate, or a
            claimed section fails its claimant or two claimants overlap on it;
            the message names the file of each offending value.
    """
    checked = [(label, check_fragment(frag, label)) for label, frag in fragments]
    raw: dict[str, Any] = {}
    sources: dict[KeyPath, str] = {}
    history: History[str] = {}
    events: list[MergeEvent[str]] = []
    for label, body in checked:
        try:
            data = to_jsonable(body)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{label}: {exc}") from exc
        deep_merge(
            raw, data, sources, label, inherit="drop", history=history, events=events
        )
    misplaced = level_issues(raw, sources, lines)
    if misplaced:
        raise ConfigValidationError(
            "\n".join(
                [f"config does not validate ({len(misplaced)} errors):"]
                + [
                    f"  {message} (in {file or '?'}{f':{line}' if line else ''})"
                    for _, message, file, line in misplaced
                ]
            )
        )
    try:
        document = ConfigDocument.model_validate(raw)
    except ValidationError as exc:
        raise ConfigValidationError(_describe(exc, sources)) from exc
    claims = claim_set(claims)
    findings = check_document(raw, claims) + setup_findings(raw)
    errors = [f for f in findings if f.severity == "error"]
    if errors:
        raise ConfigValidationError(
            "\n".join(
                [f"config does not validate ({len(errors)} errors):"]
                + [f"  {f}{_in_files(sources, f.where)}" for f in errors]
            )
        )
    return LoadedConfig(
        document=document,
        sources=sources,
        root=root,
        source=source or RunSource(),
        files=[label for label, _ in checked],
        history=history,
        events=events,
        lines={
            (label, path): line
            for label, by_path in (lines or {}).items()
            for path, line in by_path.items()
        },
        claims=claims,
        warnings=[f for f in findings if f.severity == "warning"],
    )


def _in_files(sources: Mapping[KeyPath, str], where: str) -> str:
    keys = tuple(where.split("."))
    files = sorted(
        {
            label
            for path, label in sources.items()
            if path[: len(keys)] == keys or keys[: len(path)] == path
        }
    )
    return f" (in {', '.join(files)})" if files else ""


def _describe(exc: ValidationError, sources: Mapping[KeyPath, str]) -> str:
    lines = [f"config does not validate ({exc.error_count()} errors):"]
    for error in exc.errors():
        path = tuple(str(p) for p in error["loc"])
        files = sorted(
            {label for key, label in sources.items() if key[: len(path)] == path}
        )
        while not files and path:
            path = path[:-1]
            files = sorted({sources[path]} if path in sources else set())
        where = ".".join(str(p) for p in error["loc"])
        lines.append(f"  {where}: {error['msg']} (in {', '.join(files) or '?'})")
    return "\n".join(lines)


def locate(
    sources: Mapping[KeyPath, str], line_of: Any, path: KeyPath
) -> tuple[str | None, int | None]:
    """The one file that wrote ``path`` (or everything below it) and its line."""
    for n in range(len(path), 0, -1):
        file = sources.get(path[:n])
        if file is None:
            under = sorted({f for k, f in sources.items() if k[:n] == path[:n]})
            file = under[0] if len(under) == 1 else None
        if file is not None:
            return file, line_of(file, path[:n])
    return None, None


def level_issues(
    raw: Mapping[str, Any],
    sources: Mapping[KeyPath, str],
    lines: Mapping[str, Mapping[KeyPath, int]] | None,
) -> list[tuple[KeyPath, str, str | None, int | None]]:
    """Keys set at a level that may not set them, with the file and line of each.

    Checked on the merged data before the document is validated, so the problems
    are found, and located, even when other parts of the document do not validate.
    """
    blocks: list[tuple[KeyPath, Any, str]] = []
    for section, level in (
        ("machines", "machine"),
        ("setups", "setup"),
        ("tasks", "task"),
        ("subjects", "subject"),
    ):
        for name, entity in (raw.get(section) or {}).items():
            if not isinstance(entity, Mapping):
                continue
            blocks.append(((section, name, "settings"), entity.get("settings"), level))
            if section == "tasks":
                for mode, block in (entity.get("modes") or {}).items():
                    blocks.append(((section, name, "modes", mode), block, "mode"))
    out = []
    for at, settings, level in blocks:
        if not isinstance(settings, Mapping):
            continue
        for key, message in level_problem_keys(settings, level):
            path = (*at, *key)
            file, line = locate(
                sources, lambda f, k: ((lines or {}).get(f) or {}).get(k), path
            )
            out.append((path, f"{'.'.join(at[:2])}: {message}", file, line))
    return out


def setup_findings(raw: Mapping[str, Any]) -> list[ClaimFinding]:
    """A setup whose machine, or an entity it uses, is not defined.

    A warning, not an error: all rigs share one tree, so one broken setup must not
    stop the others; resolving that setup refuses it.
    """
    machines = raw.get("machines") or {}
    out = []
    for name, setup in (raw.get("setups") or {}).items():
        if not isinstance(setup, Mapping):
            continue
        machine = machines.get(setup.get("machine"))
        if not isinstance(machine, Mapping):
            out.append(
                ClaimFinding(
                    "warning",
                    f"setups.{name}.machine",
                    f"machine {setup.get('machine')!r} is not defined",
                    "unknown-entity",
                )
            )
            continue
        entities = set(machine.get("devices") or {}) | set(machine.get("boxes") or {})
        for role, entity in (setup.get("uses") or {}).items():
            if entity not in entities:
                out.append(
                    ClaimFinding(
                        "warning",
                        f"setups.{name}.uses.{role}",
                        f"uses {entity!r}, which machine {setup.get('machine')!r} "
                        "does not have",
                        "unknown-entity",
                    )
                )
    return out


def tree_files(root: Path) -> list[Path]:
    """Return the fragment files of a config tree in load order.

    Within a section directory files are sorted by name, the same on every OS.
    """
    files: list[Path] = []
    for section in TREE_DIRS:
        directory = root / section
        if directory.is_dir():
            files += sorted(
                (
                    p
                    for p in directory.iterdir()
                    if p.is_file() and p.suffix.lower() in FRAGMENT_SUFFIXES
                ),
                key=lambda p: p.name,
            )
    return files


def source_label(
    path: Path, root: Path, source_id: str | None = None, index: int = 0
) -> str:
    """Return the provenance label of a file.

    The label is the path relative to ``root`` (``extra[<index>]:<name>`` for a
    file outside it), prefixed ``<source_id>:`` when a source id is given.
    """
    try:
        label = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        label = f"extra[{index}]:{path.name}"
    return f"{source_id}:{label}" if source_id else label


def load_config(
    root: str | Path,
    extra_files: Sequence[str | Path] = (),
    *,
    source: RunSource | None = None,
    claims: ClaimSet | None = None,
) -> LoadedConfig:
    """Load a config tree and extra files into one document.

    Args:
        root: config root holding the directories of :data:`TREE_DIRS`; a
            missing directory is skipped.
        extra_files: files merged after the tree, in order (per-run override
            files). The host file is not one of them.
        source: where the tree comes from (kind, id, revision, dirty); the
            loader never inspects version control itself.
        claims: as for :func:`merge_fragments`.

    Raises:
        ConfigSyntaxError: when a file is not valid strict YAML.
        SchemaVersionError: when any file is not schema version 3.
        ConfigError: for a file that is not a mapping, has unknown sections or is
            a host file.
        ConfigValidationError: when the merged document does not validate.
        FileNotFoundError: when an extra file does not exist.
    """
    root = Path(root)
    source = source or RunSource()
    labelled = [(source_label(p, root, source.id), p) for p in tree_files(root)]
    labelled += [
        (f"cli:-f[{index}]:{Path(extra).name}", Path(extra))
        for index, extra in enumerate(extra_files)
    ]
    fragments = []
    lines: dict[str, dict[KeyPath, int]] = {}
    for label, path in labelled:
        data, lines[label] = load_yaml_lines(read_config_text(path, label), label)
        fragments.append((label, data))
    fragments, orphans = _drop_orphan_state(fragments, root, source.id)
    loaded = merge_fragments(
        fragments, root=root, source=source, lines=lines, claims=claims
    )
    loaded.warnings += orphans
    return loaded


def _drop_orphan_state(
    fragments: list[tuple[str, Any]], root: Path, source_id: str | None
) -> tuple[list[tuple[str, Any]], list[ClaimFinding]]:
    """Remove the subjects of ``state/`` files that no other file defines.

    State outlives a subject that was removed from ``subjects/``; refusing the whole
    tree for it would stop every run. The orphan is dropped and reported by file.
    """
    prefix = f"{source_id}:state/" if source_id else "state/"
    known: set[str] = set()
    for label, data in fragments:
        if not label.startswith(prefix) and isinstance(data, Mapping):
            subjects = data.get("subjects")
            if isinstance(subjects, Mapping):
                known |= {str(k) for k in subjects}
    kept: list[tuple[str, Any]] = []
    warnings: list[ClaimFinding] = []
    for label, data in fragments:
        subjects = data.get("subjects") if isinstance(data, Mapping) else None
        if label.startswith(prefix) and isinstance(subjects, Mapping):
            orphans = [k for k in subjects if str(k) not in known]
            if orphans:
                data = {
                    **data,
                    "subjects": {k: v for k, v in subjects.items() if k not in orphans},
                }
                warnings += [
                    ClaimFinding(
                        "warning",
                        f"subjects.{k}",
                        f"{label}: state for subject {str(k)!r} that has no entry in "
                        "subjects/; ignored",
                        code="orphan-state",
                    )
                    for k in orphans
                ]
        kept.append((label, data))
    return kept, warnings
