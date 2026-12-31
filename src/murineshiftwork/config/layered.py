"""One master document of config files, indexed by name and resolved by run level.

Every config file (a tree file, a ``-f`` file of the run, or a fragment of a source
bundle) is a fragment of one document. This module loads the fragments, checks them
and keeps where every value came from; :mod:`.layered_resolve` resolves a run from the
result. Precedence comes from the run's level order alone, never from the order of
files in the tree.

**Sections.** ``machines``, ``setups`` and ``subjects`` hold *owners*: the entities a
run selects by name. ``tasks`` and ``procedures`` hold task and procedure entries.
``settings`` holds core settings keys (:data:`CORE_KEYS`). ``run`` is the run level
and comes from ``-f`` files only.

**Definition or overlay.** What a ``tasks``, ``procedures`` or ``settings`` section
means depends on the file it is in:

- In a file that defines an owner, its ``tasks``, ``procedures`` and ``settings``
  sections are that owner's *overlays* (``run`` stays the run level): they apply at the owner's level, and only when that owner takes part in the run.
  They have the same shape as anywhere else::

      subjects:
        subj-1: {id: sub-1}
      tasks:
        task-a:
          settings: {reward_ul: 3}

  The overlay ``tasks.task-a.settings.reward_ul`` applies at the subject level of
  runs of ``subj-1``. No overlay is ever nested under its owner
  (``subjects.subj-1.tasks`` is refused).
- In a file without an owner, ``tasks`` and ``procedures`` are *definitions*: the task
  level (``tasks.t.settings``, ``tasks.t.modes.m``) and the procedure level.
  ``settings`` without an owner is refused: it would apply to nothing.
- A file may hold several owners, as long as it holds no overlay section (a cohort
  of subjects in one file). A file holding overlay sections must define exactly one
  owner (one machine, one setup or one subject); otherwise it is refused, naming the
  file. Which owner a section belongs to when a file holds several is left open on
  purpose; until it is decided, such a file is ambiguous and refused.
- The owner's own settings may sit in the entry (``setups.S.settings``) or as the
  file's top-level ``settings``, not both.

**Lookup by name.** Every tree file is loaded. Each name (``machines.M``,
``setups.S``, ``subjects.s``, ``tasks.t``, ``procedures.p``) is defined in one tree
file only; a name defined in two is refused, naming both files and lines. Overlays
are not definitions: many owners' files may hold an overlay of ``tasks.t``. The run's
arguments (setup, subject, task, mode; the machine from the setup and the host)
select the entries by name, whichever file holds them, and select within the
overlays of the selected owners. Because names are unique and overlays live in their
owner's file, every key path of the tree is written by exactly one file.

**Order of files.** Tree files first, then state sources, then the run's own
fragments (``-f`` files and fragments submitted with a request, labelled
``request:<name>``), each group in the order given. ``-f`` files follow the same
rules as tree files (definitions, owners, overlays, the single-owner rule) but may
define names the tree defines: a later one overrides the same key path of the tree
or of an earlier one, and the value it replaced is kept (``history``) for
provenance. The inherit marker (``<inherit>``) removes what an earlier file set at
a key; in a tree file there is nothing earlier to remove, so it is meaningful in
``-f`` files only.

**State.** A subject's measured state (``subjects.<s>.state``) comes from a
``state/`` file of the tree (msw writes them), from any ``-f`` file, or from a
bundle entry of kind ``state`` (an agent submitting state with no file on disk).
State sources hold state and valve calibrations only. A later source replaces a
subject's state as a whole, never key by key, and the replaced values are recorded;
so the state in force, its revision and the payload hash are those of one source,
named in :attr:`LayeredConfig.state_sources`. Two ``state/`` files of one tree
holding one subject's state, or one calibration, are refused: file order would
decide. The run's fragments come after the state so that state submitted with a
run replaces what the tree holds.

**What no later file may override.**

- Identity keys, the names and ids a run selects by (:func:`is_identity`): an
  entity's ``id``, a setup's ``machine``, a subject's ``identity`` fields other
  than the descriptive ones (:data:`DESCRIPTIVE_IDENTITY_FIELDS`): ``ear_tag``,
  ``rfid`` and the fields a namespace builds the folder name from (the subject id
  is the subject's key).
- Valve calibrations (:func:`is_calibration`): only a state source may replace
  them.
- Service endpoints, tokens and secret references under a machine's ``services``:
  refused in every file (:func:`check_endpoints`); they belong to the host file.
- A secret written in a device section, and a URL, host or port in a camera
  device: refused in every file too; a camera agent's address is the host file's
  ``services.camera_agents.<agent>.url``.

Restating the value already in force is not an override. Removing an identity key,
a calibration or a subject's state with the inherit marker is refused like an
override.

Every other value may be overridden by any later level; :mod:`.layered_resolve`
reports overrides of essential parameters instead of refusing them.

**File references.** A file a device references (a camera config) is relative to
the file that names it, whichever file that is (:func:`reference_target`), so a
file can be moved with what it references. A reference in a tree file must land
inside the tree and is recorded relative to the root (normalised, so the same file
named from two folders is recorded once); one in an ``-f`` file is read from
beside that file, must stay below that file's folder (``..`` may not leave it,
symlinks followed) and is recorded as the absolute path read. No reference is read
from a secrets directory (:func:`~.resolve.read_reference_file`).

**Internal shape.** The merged document (``LayeredConfig.raw``) holds each overlay
under its owner (``("subjects", "subj-1", "tasks", "task-a", "settings", ...)``), so
the resolve finds a level's blocks by path. Lines are kept at those paths; the key a
provenance entry shows is the key as written in the file
(:meth:`LayeredConfig.written_key`).
"""

from __future__ import annotations

import hashlib
import json
import os
import posixpath
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Final, Literal

from msw_plugin_api.sections import ClaimSet
from pydantic import ValidationError

from murineshiftwork.config.claims import (
    check_document,
    claim_set,
    entity_sections,
    file_fields,
)
from murineshiftwork.config.endpoints import config_device_problems
from murineshiftwork.config.errors import (
    ConfigError,
    ConfigValidationError,
    SchemaVersionError,
    UnresolvedReferenceError,
)
from murineshiftwork.config.loader import (
    HOST_FILE_KEYS,
    FragmentKind,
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
)
from murineshiftwork.config.merge import (
    History,
    KeyPath,
    MergeEvent,
    attach_replaced,
    deep_merge,
    get_path,
    is_inherit,
    take_leaves,
    to_jsonable,
)
from murineshiftwork.config.models import (
    SCHEMA_VERSION,
    SECTIONS,
    ConfigDocument,
    endpoint_keys,
)
from murineshiftwork.config.resolve import (
    check_reference,
    parse_reference,
)
from murineshiftwork.config.run import RunSource
from murineshiftwork.config.schema import (
    declared_minor,
    schema_minor,
    schema_text,
)
from murineshiftwork.config.settings import SettingsEnvelope, check_envelope
from murineshiftwork.config.strict_yaml import load_yaml, load_yaml_lines

RUN: Final = "run"
OWNER_SECTIONS: Final = ("machines", "setups", "subjects")
"""Sections whose entries are owners: a run selects one of each by name."""
OVERLAY_SECTIONS: Final = ("settings", "tasks", "procedures")
"""Sections that are an owner's overlays in the owner's file."""
LAYERED_SECTIONS: Final = (*SECTIONS, "settings", RUN)
"""Top-level sections a fragment may hold."""

OWNER_LEVEL: Final[Mapping[str, str]] = {
    "machines": "machine",
    "setups": "setup",
    "subjects": "subject",
    RUN: RUN,
}

CORE_KEYS: Final[frozenset[str]] = frozenset(SettingsEnvelope.model_fields) - {
    "tasks",
    "procedures",
    "by_task",
}
"""Settings keys core owns, the same at every level and inside a task's blocks."""

RESERVED_TASK_KEYS: Final[frozenset[str]] = CORE_KEYS | {
    "tasks",
    "procedures",
    "by_task",
}
"""Names a task's own key may not take: a task's block holds core keys and the task's
keys side by side, so a task key of a core key's name could not be told apart."""

TASK_KEYS: Final = frozenset({"version", "requires", "settings", "modes", "mode"})
"""Keys of a task entry, a definition or an overlay alike."""
PROCEDURE_KEYS: Final = frozenset({"requires", "settings", "presets", "preset"})
"""Keys of a procedure entry, a definition or an overlay alike."""
_NOT_IN_OWNER: Final = frozenset(
    {"tasks", "procedures", "modes", "mode", "presets", "preset"}
)

DESCRIPTIVE_IDENTITY_FIELDS: Final = frozenset(
    {"registered", "project", "experiment", "comment", "aliases"}
)
"""Fields of a subject's ``identity`` that describe it rather than name the animal.
Every other identity field (``ear_tag``, ``rfid``, the fields a namespace builds the
folder name from, any field a lab adds) is an identity key: which fields a namespace
declares is known only per run, so none of them may be changed by a later file."""


BundleEntryKind = Literal["fragment", "state", "reference"]
"""What a source bundle entry is: a config fragment, measured state (read as a
``state/`` file wherever it came from) or a file a device references."""

REQUEST_PREFIX: Final = "request:"
"""Label prefix of a fragment submitted with a request rather than read from a file;
it takes part in the run as an ``-f`` file does."""


def source_kind(
    label: str,
    source_id: str | None = None,
    kinds: Mapping[str, FragmentKind] | None = None,
) -> FragmentKind:
    """What a fragment is: the kind given for its label (a bundle entry's), else by
    its label: ``state/...`` is state, ``cli:-f[...]`` and ``request:...`` are the
    run's own, anything else is a tree file."""
    if kinds and label in kinds:
        return kinds[label]
    if label.startswith(REQUEST_PREFIX):
        return "cli"
    return fragment_kind(label, source_id)


def is_identity(path: KeyPath) -> bool:
    """Whether ``path`` is an identity key: an owner's ``id``, a setup's
    ``machine``, or a subject's ``identity`` field naming the animal."""
    if len(path) == 3 and path[0] in OWNER_SECTIONS and path[2] == "id":
        return True
    if len(path) == 3 and path[0] == "setups" and path[2] == "machine":
        return True
    return (
        len(path) >= 4
        and path[0] == "subjects"
        and path[2] == "identity"
        and path[3] not in DESCRIPTIVE_IDENTITY_FIELDS
    )


def is_measured(path: KeyPath) -> bool:
    """Whether ``path`` is measured state or a calibration: a subject's ``state``
    or a valve's ``calibration``."""
    if len(path) >= 3 and path[0] == "subjects" and path[2] == "state":
        return True
    return is_calibration(path)


def is_calibration(path: KeyPath) -> bool:
    """Whether ``path`` is (inside) a valve's ``calibration``."""
    return (
        len(path) >= 7
        and path[0] == "machines"
        and path[2] == "boxes"
        and path[4] == "valves"
        and path[6] == "calibration"
    )


# --- one file ----------------------------------------------------------------------


@dataclass(frozen=True)
class FileRole:
    """What one fragment is, by its content and label.

    Attributes:
        label: the fragment's provenance label.
        kind: ``tree``, ``state`` (msw-written) or ``cli`` (a ``-f`` file).
        owners: every owner the file defines, as ``(section, name)``.
        owner: the one owner whose overlays the file holds, or ``None``.
        overlays: the overlay sections the file holds at the top level.
    """

    label: str
    kind: FragmentKind
    owners: tuple[KeyPath, ...] = ()
    owner: KeyPath | None = None
    overlays: tuple[str, ...] = ()


def check_layered_fragment(
    fragment: Any, label: str, source_id: str | None = None
) -> dict[str, Any]:
    """Return a fragment's sections after checking its version and top-level keys.

    Raises:
        SchemaVersionError: when ``schema_version`` is missing, not schema 3, or
            a minor this package does not read (:func:`~.schema.schema_minor`).
        ConfigError: for a fragment that is not a mapping, a host file, an unknown
            section, or a ``run`` section outside a ``-f`` file.
    """
    if fragment is None:
        fragment = {}
    if not isinstance(fragment, Mapping):
        raise ConfigError(f"{label}: a config file must be a mapping")
    version = fragment.get("schema_version")
    if schema_minor(version, label) is None:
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
    for key, value in body.items():
        if value is not None and not isinstance(value, Mapping):
            raise ConfigError(f"{label}: section {key!r} must be a mapping")
    if RUN in body and source_kind(label, source_id) != "cli":
        raise ConfigError(
            f"{label}: the run section belongs to the run's own -f files, not the tree"
        )
    return body


def place_fragment(
    label: str,
    body: Mapping[str, Any],
    kind: FragmentKind,
    lines: Mapping[KeyPath, int] | None = None,
) -> tuple[FileRole, dict[str, Any], dict[KeyPath, int]]:
    """Tell what a checked fragment is and move its overlays under its owner.

    Returns the file's role, the fragment in the document's internal shape (each
    overlay section under the owner's entry) and its line map at those paths.
    ``state/`` files are taken as written.

    Raises:
        ConfigError: one line naming the file, when the file holds overlay sections
            and does not define exactly one owner, sets top-level ``settings`` with
            no owner, writes the owner's settings twice, or nests an overlay under
            an owner entry.
    """
    lines = dict(lines or {})
    if kind == "state":
        problem = state_problem(body)
        if problem:
            raise ConfigError(f"{label}: {problem}")
        return FileRole(label, kind), dict(body), lines
    owners = tuple(
        (section, str(name))
        for section in OWNER_SECTIONS
        for name in (body.get(section) or {})
    )
    for section, name in owners:
        entry = body[section][name]
        if entry is not None and not isinstance(entry, Mapping):
            raise ConfigError(f"{label}: {section}.{name} must be a mapping")
        nested = sorted(str(k) for k in entry or {} if k in _NOT_IN_OWNER)
        if nested:
            raise ConfigError(
                f"{label}: {section}.{name}.{nested[0]}: an owner's overlays are "
                f"top-level sections of its file ({nested[0]}: ...), not nested "
                "under the owner"
            )
    overlays = tuple(s for s in OVERLAY_SECTIONS if body.get(s))
    if not overlays:
        return FileRole(label, kind, owners), dict(body), lines
    if not owners and "settings" in overlays:
        raise ConfigError(
            f"{label}: top-level settings apply to the file's owner, and the file "
            "defines none (no machine, setup or subject)"
        )
    if not owners:
        return FileRole(label, kind), dict(body), lines
    if len(owners) != 1:
        raise ConfigError(
            f"{label}: a file with top-level overlay sections ({', '.join(overlays)}) "
            f"must define exactly one machine, setup or subject; it defines "
            f"{len(owners)}: {', '.join('.'.join(o) for o in owners)}"
        )
    owner = owners[0]
    section, name = owner
    raw_name = next(k for k in body[section] if str(k) == name)
    entry = dict(body[section][raw_name] or {})
    if "settings" in overlays and entry.get("settings"):
        raise ConfigError(
            f"{label}: the settings of {section}.{name} are written twice (in the "
            "entry and as the file's top-level settings); write them once"
        )
    for overlay in overlays:
        entry[overlay] = body[overlay]
    placed = {k: v for k, v in body.items() if k not in overlays and k != section}
    placed[section] = {
        **{k: v for k, v in body[section].items() if k != raw_name},
        raw_name: entry,
    }
    moved = {
        (path if path[0] not in overlays else (*owner, *path)): line
        for path, line in lines.items()
    }
    return FileRole(label, kind, owners, owner, overlays), placed, moved


def state_problem(body: Mapping[str, Any]) -> str | None:
    """Why a state source holds more than measured state, or ``None``: it may hold
    ``subjects.<s>.state`` and ``machines.<m>.boxes.<b>.valves.<n>.calibration``."""
    for key, section in body.items():
        if key == "subjects":
            for name, entry in (section or {}).items():
                extra = sorted(str(k) for k in (entry or {}) if k != "state")
                if extra:
                    return (
                        f"subjects.{name}.{extra[0]}: a state source holds state only"
                    )
        elif key == "machines":
            for name, machine in (section or {}).items():
                for path, _ in _leaf_paths(machine, ("machines", str(name))):
                    if not is_calibration(path):
                        return (
                            f"{'.'.join(path)}: a state source holds valve "
                            "calibrations only"
                        )
        else:
            return f"{key}: a state source holds subjects' state and calibrations only"
    return None


def is_state_document(body: Any) -> bool:
    """Whether a fragment holds measured state only (a subject's state, a valve
    calibration) and some of it: a state document, read as a ``state/`` file
    wherever it comes from (an ``-f`` file, a run's returned state)."""
    if not isinstance(body, Mapping):
        return False
    rest = {k: v for k, v in body.items() if k != "schema_version"}
    if not rest or state_problem(rest) is not None:
        return False
    subjects = rest.get("subjects") or {}
    return bool(rest.get("machines")) or any(
        isinstance(e, Mapping) and "state" in e for e in subjects.values()
    )


def _leaf_paths(value: Any, path: KeyPath) -> Iterable[tuple[KeyPath, Any]]:
    if isinstance(value, Mapping) and value and not is_calibration(path):
        for key, sub in value.items():
            yield from _leaf_paths(sub, (*path, str(key)))
    else:
        yield path, value


def check_state_files(
    placed: Sequence[tuple[str, Mapping[str, Any]]],
    roles: Mapping[str, FileRole],
    source_id: str | None,
    line_of: Any,
) -> None:
    """Refuse a subject whose state two ``state/`` files of the tree hold: the
    later file would replace the earlier whole, so file order would decide.

    Raises:
        ConfigError: one line per subject, naming both files.
    """
    first: dict[str, str] = {}
    problems = []
    for label, body in placed:
        if roles[label].kind != "state" or fragment_kind(label, source_id) != "state":
            continue
        for name, entry in (body.get("subjects") or {}).items():
            if not isinstance(entry, Mapping) or "state" not in entry:
                continue
            path = ("subjects", str(name), "state")
            if str(name) in first:
                problems.append(
                    f"{'.'.join(path)}: in {_at(first[str(name)], path, line_of)} and "
                    f"{_at(label, path, line_of)}; a subject's state belongs in one "
                    "state file"
                )
            first.setdefault(str(name), label)
    if problems:
        raise ConfigError("\n".join(problems))


def defined_names(role: FileRole, body: Mapping[str, Any]) -> list[tuple[KeyPath, str]]:
    """The names a tree file defines: its owners, and its task and procedure
    entries when it has no owner (in an owner's file they are overlays)."""
    out = [(owner, role.label) for owner in role.owners]
    if not role.owners:
        out += [
            ((section, str(name)), role.label)
            for section in ("tasks", "procedures")
            for name in (body.get(section) or {})
        ]
    return out


def check_unique_names(named: Iterable[tuple[KeyPath, str]], line_of: Any) -> None:
    """Refuse a name that two tree files define.

    Raises:
        ConfigError: one line per name, naming both files and lines.
    """
    first: dict[KeyPath, str] = {}
    problems = []
    for name, label in named:
        if name in first and first[name] != label:
            problems.append(
                f"{'.'.join(name)}: defined in {_at(first[name], name, line_of)} and "
                f"{_at(label, name, line_of)}"
            )
        first.setdefault(name, label)
    if problems:
        raise ConfigError(
            f"{len(problems)} names are defined in two tree files; each name "
            "belongs in one file:\n  " + "\n  ".join(problems)
        )


def _at(label: str | None, path: KeyPath, line_of: Any) -> str:
    line = line_of(label, path)
    return f"{label or '?'}{f':{line}' if line else ''}"


# --- the document --------------------------------------------------------------------


@dataclass
class LayeredConfig(LoadedConfig):
    """A merged master document with where each value came from.

    ``document`` holds the entity part only, validated by the document model (owners
    without their settings and overlays, tasks with ``version`` and ``requires``,
    procedures with ``requires``); ``raw`` is the whole merged document in the
    internal shape (overlays under their owner). ``roles`` says what each file is;
    ``hashes`` is the sha256 of every file by label. ``references`` holds the
    referenced files' text by path when the config came from a bundle;
    ``reference_root`` is where a reference from a fragment that is no file on disk
    is read from when there is no tree (``root`` is used when there is one); a
    reference in a file is relative to that file (:func:`reference_target`).
    """

    raw: dict[str, Any] = field(default_factory=dict)
    roles: dict[str, FileRole] = field(default_factory=dict)
    hashes: dict[str, str] = field(default_factory=dict)
    references: dict[str, str] | None = None
    reference_root: Path | None = None
    state_sources: dict[str, str] = field(default_factory=dict)
    """Per subject, the label of the source its state came from: a ``state/`` file
    of the tree, a subject's own file, an ``-f`` file or a request's state entry."""
    file_paths: dict[str, Path] = field(default_factory=dict)
    """The path of each file read from disk, by label (tree and ``-f`` files): a
    file reference is read relative to the file that names it."""

    def written_key(self, label: str | None, path: KeyPath) -> KeyPath:
        """The key path as written in file ``label`` of the internal ``path``: an
        overlay's path without its owner prefix."""
        role = self.roles.get(label or "")
        if (
            role is not None
            and role.owner is not None
            and path[:2] == role.owner
            and len(path) > 2
            and path[2] in role.overlays
        ):
            return path[2:]
        return path


def load_layered(
    root: str | Path | None,
    extra_files: Sequence[str | Path] = (),
    *,
    source: RunSource | None = None,
    claims: ClaimSet | None = None,
    reference_root: str | Path | None = None,
) -> LayeredConfig:
    """Load a config tree (or none, with ``root=None``) and the run's ``-f`` files
    into one master document.

    A file referenced by a device (a camera config) is read relative to the file
    that names it (:func:`reference_target`). ``reference_root`` is where a
    reference from a fragment that is no file on disk is read from when there is
    no tree.

    Raises:
        ConfigError: as :func:`merge_layered`, and for unreadable files.
    """
    source = source or RunSource()
    base = Path(root) if root is not None else None
    labelled = labelled_files(base, extra_files, source.id)
    fragments, lines, hashes = read_files(labelled)
    loaded = merge_layered(
        fragments,
        lines=lines,
        hashes=hashes,
        root=base,
        source=source,
        claims=claims,
        reference_root=Path(reference_root) if reference_root is not None else None,
    )
    loaded.file_paths = dict(labelled)
    return loaded


def merge_layered(
    fragments: Sequence[tuple[str, Any]],
    *,
    lines: Mapping[str, Mapping[KeyPath, int]] | None = None,
    hashes: Mapping[str, str] | None = None,
    root: Path | None = None,
    source: RunSource | None = None,
    claims: ClaimSet | None = None,
    references: dict[str, str] | None = None,
    reference_root: Path | None = None,
    kinds: Mapping[str, FragmentKind] | None = None,
) -> LayeredConfig:
    """Merge parsed fragments into one master document and check it.

    ``kinds`` gives the kind of a fragment by label where its label does not say it
    (a bundle's state entries); see :func:`source_kind`. A run's own fragment that
    is a state document (:func:`is_state_document`) is a state source too.

    Order: tree files, then ``state/`` files, then ``-f`` files, each group in the
    order given (see the module docstring for the rules).

    Raises:
        SchemaVersionError: a fragment is not schema version 3.
        ConfigError: a fragment is malformed, breaks the single-owner rule, two
            tree files define one name, or a later file overrides an identity key,
            measured state or a calibration.
        ConfigValidationError: a block does not have the shape of its section, or
            the entity part does not validate; each problem names its file and line.
    """
    source = source or RunSource()
    # a run's own fragment holding state only is a state document, as a state/ file
    kinds = dict(kinds or {})
    for label, frag in fragments:
        if source_kind(label, source.id, kinds) == "cli" and is_state_document(frag):
            kinds[label] = "state"
    order = {"tree": 0, "state": 1, "cli": 2}
    checked = sorted(
        (
            (label, check_layered_fragment(frag, label, source.id))
            for label, frag in fragments
        ),
        key=lambda item: order[source_kind(item[0], source.id, kinds)],
    )
    checked, orphans = _drop_orphan_state(checked, root or Path(), source.id)
    roles: dict[str, FileRole] = {}
    placed_lines: dict[str, dict[KeyPath, int]] = {}
    placed: list[tuple[str, dict[str, Any]]] = []
    named: list[tuple[KeyPath, str]] = []
    for label, body in checked:
        kind = source_kind(label, source.id, kinds)
        role, internal, at = place_fragment(label, body, kind, (lines or {}).get(label))
        roles[label], placed_lines[label] = role, at
        placed.append((label, internal))
        if kind == "tree":
            named += defined_names(role, body)

    def line_of(file: str | None, path: KeyPath) -> int | None:
        by_path = placed_lines.get(file or "") or {}
        for n in range(len(path), 0, -1):
            if path[:n] in by_path:
                return by_path[path[:n]]
        return None

    check_unique_names(named, line_of)
    check_state_files(placed, roles, source.id, line_of)
    # calibrations of two state files of the tree: one path, one file
    check_exclusive(
        [
            (label, body)
            for label, body in placed
            if roles[label].kind == "state"
            and fragment_kind(label, source.id) == "state"
        ],
        lines,
        source.id,
    )
    raw: dict[str, Any] = {}
    sources: dict[KeyPath, str] = {}
    history: History[str] = {}
    events: list[MergeEvent[str]] = []
    for label, body in placed:
        try:
            data = to_jsonable(body)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{label}: {exc}") from exc
        taken = _take_states(raw, data, sources, history, label)
        deep_merge(
            raw, data, sources, label, inherit="drop", history=history, events=events
        )
        for path, replaced in taken.items():
            attach_replaced(replaced, get_path(raw, path), path, history)
    check_protected(raw, sources, history, events, line_of, source.id, kinds)
    check_endpoints(raw, sources, line_of)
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
    checked_part = entity_document(raw, with_settings=True)
    findings = check_document(checked_part, claims) + setup_findings(checked_part)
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
        schema_minor=max((declared_minor(f) for _, f in fragments), default=0),
        sources=sources,
        root=root,
        source=source,
        files=[label for label, _ in placed],
        history=history,
        events=events,
        lines={
            (label, path): line
            for label, by_path in placed_lines.items()
            for path, line in by_path.items()
        },
        claims=claims,
        warnings=[f for f in findings if f.severity == "warning"] + orphans,
        raw=raw,
        roles=roles,
        hashes=dict(hashes or {}),
        references=references,
        reference_root=reference_root,
        state_sources=_state_sources(raw, sources),
    )


def _take_states(
    raw: dict[str, Any],
    data: Mapping[str, Any],
    sources: dict[KeyPath, str],
    history: History[str],
    label: str,
) -> dict[KeyPath, list[Any]]:
    """Remove each subject's state that ``data`` brings anew, so the new state
    replaces it whole, never key by key; return what was removed, by path, to be
    recorded as replaced.

    Raises:
        ConfigError: ``data`` removes a subject's state with the inherit marker.
    """
    out: dict[KeyPath, list[Any]] = {}
    for name, entry in (data.get("subjects") or {}).items():
        if not isinstance(entry, Mapping) or "state" not in entry:
            continue
        path: KeyPath = ("subjects", name, "state")
        if is_inherit(entry["state"]):
            raise ConfigError(
                f"{'.'.join(path)}: cannot be removed with <inherit> (in {label})"
            )
        old = get_path(raw, path)
        if old is not None:
            out[path] = take_leaves(old, path, sources, history)
            del raw["subjects"][name]["state"]
    return out


def _state_sources(
    raw: Mapping[str, Any], sources: Mapping[KeyPath, str]
) -> dict[str, str]:
    out: dict[str, str] = {}
    for path, label in sources.items():
        if len(path) >= 3 and path[0] == "subjects" and path[2] == "state":
            out.setdefault(path[1], label)
    return {name: out[name] for name in raw.get("subjects") or {} if name in out}


def check_protected(
    raw: Mapping[str, Any],
    sources: Mapping[KeyPath, str],
    history: History[str],
    events: Sequence[MergeEvent[str]],
    line_of: Any,
    source_id: str | None = None,
    kinds: Mapping[str, FragmentKind] | None = None,
) -> None:
    """Refuse a later file that overrides an identity key or a calibration, or
    removes either or a subject's state with the inherit marker (see the module
    docstring). A subject's state is replaced whole by a later source; that is not
    refused.

    Raises:
        ConfigError: one line per override, naming both files and lines.
    """
    problems: list[str] = []

    def check(path: KeyPath, old_label: str, value: Any, new_label: str) -> None:
        where = (
            f"(written in {_at(old_label, path, line_of)}, overridden in "
            f"{_at(new_label, path, line_of)})"
        )
        if get_path(raw, path) == value:
            return  # restating a value is not an override
        if is_identity(path):
            problems.append(
                f"{'.'.join(path)}: an identity key cannot be overridden {where}"
            )
        elif (
            is_calibration(path) and source_kind(new_label, source_id, kinds) != "state"
        ):
            problems.append(
                f"{'.'.join(path)}: a valve calibration is measured state, written "
                f"by msw, not overridden by a config file {where}"
            )

    for leaf, replaced in history.items():
        new_label = sources.get(leaf)
        if new_label is None:
            continue
        for old in replaced:
            if old.label != new_label:
                check(old.path, old.label, old.value, new_label)
    for event in events:
        if event.action == "cleared" and (
            is_identity(event.path) or is_measured(event.path)
        ):
            problems.append(
                f"{'.'.join(event.path)}: cannot be removed with <inherit> "
                f"(in {_at(event.label, event.path, line_of)})"
            )
    if problems:
        raise ConfigError("\n".join(problems))


def check_endpoints(
    raw: Mapping[str, Any], sources: Mapping[KeyPath, str], line_of: Any
) -> None:
    """Refuse a service endpoint, token or secret reference in the config, and a
    written secret in a device or an endpoint in a camera device
    (:mod:`~murineshiftwork.config.endpoints`), naming the file and line (the
    document model refuses them too, without the place).

    Raises:
        ConfigError: one line per key.
    """
    problems = []
    for m_name, machine in (raw.get("machines") or {}).items():
        services = machine.get("services") if isinstance(machine, Mapping) else None
        for s_name, service in (services or {}).items():
            for where in endpoint_keys(service, f"machines.{m_name}.services.{s_name}"):
                path = tuple(where.split("."))
                problems.append(
                    f"{where}: endpoints and tokens belong in the host file "
                    f"(~/.msw-machine.yaml) or --host-set, not the config (in "
                    f"{_where(sources, line_of, path)})"
                )
    for path, message in config_device_problems(raw):
        problems.append(
            f"{_where(sources, line_of, path)}: {'.'.join(path)}: {message}"
        )
    if problems:
        raise ConfigError("\n".join(problems))


def _where(sources: Mapping[KeyPath, str], line_of: Any, path: KeyPath) -> str:
    file, line = locate(sources, line_of, path)
    return f"{file or '?'}{f':{line}' if line else ''}"


def entity_document(
    raw: Mapping[str, Any], *, with_settings: bool = False
) -> dict[str, Any]:
    """The part of a master document the document model validates: owners without
    overlays (and without settings, unless ``with_settings``), tasks with
    ``version`` and ``requires``, procedures with ``requires``.

    Owner settings are typed by :func:`shape_problems` instead: the document model
    would also apply the per-level key rules, which the layered model drops.
    """
    out: dict[str, Any] = {}
    drop = set(OVERLAY_SECTIONS) - ({"settings"} if with_settings else set())
    for section in OWNER_SECTIONS:
        out[section] = {
            name: {k: v for k, v in entity.items() if k not in drop}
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
    """Every block that does not have the shape of its section, as ``(key path,
    message)``.

    The shape is the same wherever a section appears (definition, any owner's
    overlay, ``run``): a task entry holds :data:`TASK_KEYS`, a procedure entry
    :data:`PROCEDURE_KEYS`; an owner's settings hold core keys; a task's settings
    and mode blocks hold core keys and the task's own keys, never a nested
    ``tasks``, ``procedures`` or ``by_task``. Core keys are typed by the settings
    envelope. Which level sets which key is not restricted.
    """
    out: list[tuple[KeyPath, str]] = []

    def dotted(path: KeyPath) -> str:
        return ".".join(path)

    def mapping(value: Any, path: KeyPath) -> bool:
        if value is None or isinstance(value, Mapping):
            return True
        out.append((path, f"{dotted(path)}: must be a mapping"))
        return False

    def envelope(block: Mapping[str, Any], path: KeyPath) -> None:
        core = {k: v for k, v in block.items() if k in CORE_KEYS}
        if not core:
            return
        try:
            check_envelope(core)
        except ValueError as exc:
            out.append((path, f"{dotted(path)}: {exc}"))

    def owner_settings(value: Any, path: KeyPath) -> None:
        if not mapping(value, path) or not value:
            return
        for key in sorted(str(k) for k in value if k not in CORE_KEYS):
            hint = (
                "a task's or procedure's keys go in the owner's file under "
                "tasks.<task>.settings or procedures.<name>.settings"
                if key in ("tasks", "procedures", "by_task")
                else f"core keys: {', '.join(sorted(CORE_KEYS))}"
            )
            out.append(
                ((*path, key), f"{dotted((*path, key))}: not a core key; {hint}")
            )
        envelope(value, path)

    def task_block(value: Any, path: KeyPath) -> None:
        if not mapping(value, path) or not value:
            return
        for key in ("tasks", "procedures", "by_task"):
            if key in value:
                out.append(
                    (
                        (*path, key),
                        f"{dotted((*path, key))}: a task's block holds core keys and "
                        "the task's own keys, never another block",
                    )
                )
        envelope(value, path)

    def entry_keys(value: Any, path: KeyPath, allowed: frozenset[str]) -> bool:
        if not mapping(value, path) or not value:
            return False
        for key in sorted(str(k) for k in value if k not in allowed):
            out.append(
                (
                    (*path, key),
                    f"{dotted((*path, key))}: unknown key (an entry of "
                    f"{path[-2]} holds {', '.join(sorted(allowed))})",
                )
            )
        return True

    def task_entry(value: Any, path: KeyPath) -> None:
        if not entry_keys(value, path, TASK_KEYS):
            return
        task_block(value.get("settings"), (*path, "settings"))
        if mapping(value.get("modes"), (*path, "modes")):
            for mode, block in (value.get("modes") or {}).items():
                task_block(block, (*path, "modes", str(mode)))
        if not isinstance(value.get("mode"), str | None):
            out.append(((*path, "mode"), f"{dotted((*path, 'mode'))}: a mode name"))

    def procedure_entry(value: Any, path: KeyPath) -> None:
        if not entry_keys(value, path, PROCEDURE_KEYS):
            return
        mapping(value.get("settings"), (*path, "settings"))
        if mapping(value.get("presets"), (*path, "presets")):
            for preset, block in (value.get("presets") or {}).items():
                mapping(block, (*path, "presets", str(preset)))
        if not isinstance(value.get("preset"), str | None):
            out.append(
                ((*path, "preset"), f"{dotted((*path, 'preset'))}: a preset name")
            )

    def holder(value: Mapping[str, Any], path: KeyPath) -> None:
        for name, entry in (value.get("tasks") or {}).items():
            task_entry(entry, (*path, "tasks", str(name)))
        for name, entry in (value.get("procedures") or {}).items():
            procedure_entry(entry, (*path, "procedures", str(name)))

    holder(raw, ())
    for section in OWNER_SECTIONS:
        for name, owner in (raw.get(section) or {}).items():
            if isinstance(owner, Mapping):
                owner_settings(owner.get("settings"), (section, name, "settings"))
                holder(owner, (section, name))
    run = raw.get(RUN)
    if isinstance(run, Mapping):
        for key in sorted(str(k) for k in run if k not in OVERLAY_SECTIONS):
            out.append(
                (
                    (RUN, key),
                    f"run.{key}: unknown key (run holds {', '.join(OVERLAY_SECTIONS)})",
                )
            )
        owner_settings(run.get("settings"), (RUN, "settings"))
        holder(run, (RUN,))
    return out


# --- source bundle -------------------------------------------------------------------


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _entry_version(text: str, label: str) -> str | None:
    """The config schema version a bundled file declares, as ``3.<minor>``, or
    ``None`` when it declares no schema 3 version (the loader refuses it)."""
    try:
        data = load_yaml(text.removeprefix("\ufeff"), label)
        if not isinstance(data, Mapping):
            return None
        minor = schema_minor(data.get("schema_version"), label)
    except ConfigError:
        return None
    return None if minor is None else schema_text(minor)


def bundle_entries(
    root: str | Path | None,
    extra_files: Sequence[str | Path] = (),
    *,
    references: Iterable[str] = (),
    reference_root: str | Path | None = None,
    source_id: str | None = None,
    only: Iterable[str] | None = None,
) -> list[dict[str, str]]:
    """The source bundle of a tree and ``-f`` files.

    One entry per file, ``{label, kind, schema_version, sha256, text}``: the
    fragments in load order (``kind: state`` for ``state/`` files, ``fragment``
    for the others), then the referenced files (``references``, paths relative to
    the root, or to ``reference_root`` when there is no tree; ``kind: reference``,
    labelled by that path). ``schema_version`` is the config schema version a
    fragment declares (``3.<minor>``; none on a reference), so a reader can refuse
    a newer one before parsing the text. ``text`` is the file's bytes as UTF-8, a
    BOM included, so the sha256 of the text is the file's hash. ``only`` keeps just
    the labels named (a per-run bundle, :func:`contributing_files`).
    """
    base = Path(root) if root is not None else None
    ref_base = (
        base
        if base is not None
        else (Path(reference_root) if reference_root is not None else None)
    )
    keep = set(only) if only is not None else None
    out: list[dict[str, str]] = []

    def entry(label: str, kind: BundleEntryKind, path: Path) -> dict[str, str]:
        data = path.read_bytes()
        text = data.decode("utf-8")
        version = None if kind == "reference" else _entry_version(text, label)
        return {
            "label": label,
            "kind": kind,
            **({"schema_version": version} if version is not None else {}),
            "sha256": hashlib.sha256(data).hexdigest(),
            "text": text,
        }

    for label, path in labelled_files(base, extra_files, source_id):
        if keep is None or label in keep:
            kind = fragment_kind(label, source_id)
            out.append(entry(label, "state" if kind == "state" else "fragment", path))
    wanted = sorted(set(references))
    if wanted and ref_base is None:
        raise UnresolvedReferenceError(
            "referenced files need a root to be read from: a tree or reference_root"
        )
    for reference in wanted:
        if keep is not None and reference not in keep:
            continue
        assert ref_base is not None
        rel = check_reference(reference)
        out.append(entry(reference, "reference", ref_base.joinpath(*rel.parts)))
    return out


def bundle(
    root: str | Path | None,
    extra_files: Sequence[str | Path] = (),
    **kw: Any,
) -> str:
    """The source bundle as JSON text (:func:`bundle_entries`)."""
    return json.dumps(bundle_entries(root, extra_files, **kw), ensure_ascii=False)


def load_bundle(
    data: str | Sequence[Mapping[str, str]],
    *,
    source: RunSource | None = None,
    claims: ClaimSet | None = None,
) -> LayeredConfig:
    """Load a master document from a source bundle, with the bundle's labels.

    Each entry's ``kind`` says what it is. A ``state`` entry is read as a ``state/``
    file whatever its label (``request:<name>`` for state an agent submits with
    the run), so it folds into the subjects' state, replaces a subject's state
    whole, and counts in the state revision and the payload hash. A ``fragment``
    entry is a tree file or the run's own (``cli:-f[...]``, ``request:...``) by its
    label; a ``reference`` entry is a file a device references. An entry's
    ``schema_version`` (bundles written before it have none) is checked before its
    text is parsed, and must be the version the text declares.

    Raises:
        SchemaVersionError: an entry's ``schema_version`` is not schema 3 or is a
            minor this package does not read; one line naming the entry.
        ConfigError: an entry has no valid ``kind``, its ``schema_version``
            differs from its text's, a fragment is labelled as a
            ``state/`` file, or its text does not match its sha256; and as
            :func:`merge_layered`.
    """
    entries = json.loads(data) if isinstance(data, str) else data
    source = source or RunSource()
    fragments: list[tuple[str, Any]] = []
    lines: dict[str, dict[KeyPath, int]] = {}
    hashes: dict[str, str] = {}
    references: dict[str, str] = {}
    kinds: dict[str, FragmentKind] = {}
    for entry in entries:
        label, text, kind = entry["label"], entry["text"], entry.get("kind")
        if kind not in ("fragment", "state", "reference"):
            raise ConfigError(
                f"bundle entry {label}: kind is {kind!r}, expected fragment, state "
                "or reference"
            )
        if _sha(text) != entry["sha256"]:
            raise ConfigError(f"bundle entry {label}: text does not match its sha256")
        hashes[label] = entry["sha256"]
        if kind == "reference":
            references[label] = text
            continue
        if kind == "state":
            kinds[label] = "state"
        elif source_kind(label, source.id) == "state":
            raise ConfigError(
                f"bundle entry {label}: a fragment labelled as a state file; give it "
                "kind state"
            )
        declared = entry.get("schema_version")
        minor = None if declared is None else schema_minor(declared, label)
        if declared is not None and minor is None:
            raise SchemaVersionError(
                f"bundle entry {label}: schema_version is {declared!r}, this loader "
                f"reads {SCHEMA_VERSION} only"
            )
        parsed, lines[label] = load_yaml_lines(text.removeprefix("\ufeff"), label)
        if minor is not None and declared_minor(parsed) != minor:
            raise ConfigError(
                f"bundle entry {label}: schema_version {declared} differs from the "
                f"file's {schema_text(declared_minor(parsed))}"
            )
        fragments.append((label, parsed))
    return merge_layered(
        fragments,
        lines=lines,
        hashes=hashes,
        source=source,
        claims=claims,
        references=references,
        kinds=kinds,
    )


def bundle_reference_loader(references: Mapping[str, str]) -> Any:
    """A reference hook reading the bundle's referenced files."""

    def load(reference: str) -> Any:
        check_reference(reference)
        if reference not in references:
            raise UnresolvedReferenceError(
                f"referenced file {reference!r} is not in the bundle"
            )
        return parse_reference(references[reference].removeprefix("﻿"), reference)

    return load


def naming_file(config: LayeredConfig, path: KeyPath) -> str | None:
    """The label of the file that wrote the value at ``path`` (internal shape), or
    of the nearest parent written whole (a list is written whole)."""
    for n in range(len(path), 0, -1):
        if path[:n] in config.sources:
            return config.sources[path[:n]]
    return None


def reference_target(
    config: LayeredConfig, path: KeyPath, reference: str
) -> tuple[str, Path | None]:
    """Where a device's file reference points: relative to the file that names it.

    ``path`` is the internal key path of the device field holding the reference.
    Returns ``(recorded, file)``: for a tree or ``state/`` file, on disk or a bundle
    entry with its tree label, the reference relative to the config root,
    normalised, and ``None``; for an ``-f`` file on disk the absolute path of the
    referenced file, as both. A run fragment that is no file on disk (a bundle's
    ``cli:-f[...]`` entry, a request's) is relative to the root.

    Raises:
        UnresolvedReferenceError: the reference is malformed, one from a tree
            file leads outside the config root, or one from an ``-f`` file leads
            outside that file's folder (symlinks followed).
    """
    rel = check_reference(reference, parents=True)
    label = naming_file(config, path)
    source_id = config.source.id if config.source is not None else None
    on_disk = config.file_paths.get(label or "")
    run_own = label is not None and source_kind(label, source_id) == "cli"
    if run_own and on_disk is not None:
        folder_on_disk = on_disk.absolute().parent
        target = Path(os.path.normpath(folder_on_disk.joinpath(*rel.parts)))
        inside = target.resolve().is_relative_to(folder_on_disk.resolve())
        if not target.is_relative_to(folder_on_disk) or not inside:
            raise UnresolvedReferenceError(
                f"file reference {reference!r} in {label} leads outside that "
                "file's folder"
            )
        return str(target), target
    if label is not None and not run_own:
        # a tree file's label is its path in the tree, on disk or in a bundle
        prefix = f"{source_id}:" if source_id else ""
        folder = PurePosixPath(label.removeprefix(prefix)).parent
    else:
        folder = PurePosixPath(".")
    recorded = posixpath.normpath((folder / rel).as_posix())
    if recorded == ".." or recorded.startswith("../"):
        raise UnresolvedReferenceError(
            f"file reference {reference!r} in {label or 'the config'} leads outside "
            "the config root"
        )
    return recorded, None


def referenced_files(config: LayeredConfig) -> list[str]:
    """The files the document's devices reference (camera configs) and the
    namespace spec files its machines and setups name: paths relative to the
    reference root, which a bundle carries beside the fragments. A reference is
    relative to the file that names it (:func:`reference_target`)."""
    from murineshiftwork.namespace.in_use import is_file_reference

    out: set[str] = set()
    for section in ("machines", "setups"):
        for name, owner in (config.raw.get(section) or {}).items():
            ref = owner.get("namespace") if isinstance(owner, Mapping) else None
            if isinstance(ref, str) and is_file_reference(ref):
                path = (section, name, "namespace")
                out.add(reference_target(config, path, ref)[0])
    for machine_name, machine in (config.raw.get("machines") or {}).items():
        if not isinstance(machine, Mapping):
            continue
        for keys, section in entity_sections(machine):
            if keys[0] != "devices" or not isinstance(section, Mapping):
                continue
            for name in file_fields(config.claims, machine, keys):
                reference = section.get(name)
                if isinstance(reference, str):
                    path = ("machines", machine_name, *keys, name)
                    out.add(reference_target(config, path, reference)[0])
    return sorted(out)


__all__ = [
    "CORE_KEYS",
    "DESCRIPTIVE_IDENTITY_FIELDS",
    "LAYERED_SECTIONS",
    "OVERLAY_SECTIONS",
    "OWNER_SECTIONS",
    "RESERVED_TASK_KEYS",
    "RUN",
    "FileRole",
    "LayeredConfig",
    "bundle",
    "bundle_entries",
    "bundle_reference_loader",
    "check_layered_fragment",
    "check_protected",
    "check_unique_names",
    "entity_document",
    "is_identity",
    "is_calibration",
    "is_measured",
    "source_kind",
    "load_bundle",
    "load_layered",
    "merge_layered",
    "place_fragment",
    "naming_file",
    "reference_target",
    "referenced_files",
    "shape_problems",
]
