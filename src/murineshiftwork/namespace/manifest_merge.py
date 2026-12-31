"""Read a session container's manifest as one, from every manifest file in it.

A session recorded on several hosts has a ``session_manifest.yaml`` in each
host's copy of the container. Gathering the copies into one folder leaves more
than one manifest: renamed fragments (``session_manifest.<id>.yaml``) or copy
tool duplicates (``session_manifest (2).yaml``). Each lists only what its writer
knew about. The merged manifest is the reader's view of all of them; it is never
written back, so no file gains a second writer.

Merge rules, per acquisition entry (keyed by ``basename``):

- An entry with ``role: observer`` comes from a run that joined a recording it
  does not own. Any other entry is an owner entry, including ``location: remote``
  entries written by the program that started the remote recording.
- Lifecycle (``started_at``, ``ended_at``, ``status``) comes from the owner. When
  several files hold owner entries that differ, an ended entry wins over a
  running one (a later copy of the same file); two ended entries that disagree
  are a conflict, reported with both files.
- Observer entries add their ``observations`` and any key the owner lacks.
- An acquisition only observers list has ``status: unknown`` and
  ``observed_only: true``: its owner's manifest is not in the folder.

Top-level keys other than ``acquisitions`` are taken from the first file that
has them; a different value in another file is a conflict, except the version
stamps, which are notes.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from murineshiftwork.io.text import read_text

SESSION_MANIFEST_NAME = "session_manifest.yaml"

# session_manifest.yaml, session_manifest.<id>.yaml, session_manifest (2).yaml
_SESSION_MANIFEST_RE = re.compile(r"^session_manifest(\.[^.\s]+| \(\d+\))?\.yaml$")

UNKNOWN_STATUS = "unknown"

_LIFECYCLE_KEYS = ("started_at", "ended_at", "status")
_VERSION_KEYS = frozenset({"msw_manifest_version", "msw_namespace_version"})


def is_session_manifest_name(name: str) -> bool:
    """True for ``session_manifest.yaml`` and its fragment or copy names."""
    return bool(_SESSION_MANIFEST_RE.match(name))


def session_manifest_files(container: str | Path) -> list[Path]:
    """Every session manifest file in ``container``, ``session_manifest.yaml`` first."""
    container = Path(container)
    try:
        files = [
            p
            for p in container.iterdir()
            if p.is_file() and is_session_manifest_name(p.name)
        ]
    except (FileNotFoundError, NotADirectoryError, PermissionError):
        return []
    return sorted(files, key=lambda p: (p.name != SESSION_MANIFEST_NAME, p.name))


@dataclass
class MergedSessionManifest:
    """The merged view of a container's session manifest files.

    Attributes:
        container: The session container.
        sources: The files read, in merge order.
        data: The merged manifest, in the shape of one ``session_manifest.yaml``.
        provenance: ``basename -> {"owner": file name or None,
            "observers": [file names]}``.
        conflicts: Disagreements the merge could not resolve; the value from the
            first file in ``sources`` is kept.
        notes: Differences the merge resolved (a running entry superseded by an
            ended one, differing version stamps).
        unreadable: Files that could not be parsed, with the error.
    """

    container: Path
    sources: list[Path] = field(default_factory=list)
    data: dict = field(default_factory=dict)
    provenance: dict[str, dict] = field(default_factory=dict)
    conflicts: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)

    @property
    def is_split(self) -> bool:
        """More than one manifest file was merged."""
        return len(self.sources) > 1

    @property
    def acquisitions(self) -> list[dict]:
        return self.data.get("acquisitions") or []


def _load(path: Path) -> dict:
    data = yaml.safe_load(read_text(path))
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("not a mapping")
    return data


def _entries(data: dict) -> list[dict]:
    # "sessions" is the pre-4.2 name of the list
    entries = data.get("acquisitions") or data.get("sessions") or []
    return [e for e in entries if isinstance(e, dict) and _basename(e)]


def _basename(entry: dict) -> str | None:
    return entry.get("basename") or entry.get("session_dir")


def _is_observer(entry: dict) -> bool:
    return entry.get("role") == "observer"


def _ended(entry: dict) -> bool:
    return entry.get("status") not in (None, "running")


def _pick_owner(
    basename: str, owners: list[tuple[str, dict]], out: MergedSessionManifest
) -> tuple[str, dict]:
    first_name, first = owners[0]
    chosen_name, chosen = first_name, first
    for name, entry in owners[1:]:
        if entry == chosen:
            continue
        if _ended(entry) and not _ended(chosen):
            out.notes.append(
                f"{basename}: running entry in {chosen_name} superseded by the "
                f"ended entry in {name}"
            )
            chosen_name, chosen = name, entry
        elif _ended(chosen) and not _ended(entry):
            out.notes.append(
                f"{basename}: running entry in {name} superseded by the "
                f"ended entry in {chosen_name}"
            )
        else:
            differing = sorted(
                k for k in set(entry) | set(chosen) if entry.get(k) != chosen.get(k)
            )
            out.conflicts.append(
                f"{basename}: owner entries differ in {chosen_name} and {name} "
                f"({', '.join(differing)}); kept {chosen_name}"
            )
    return chosen_name, chosen


def _add_observer(merged: dict, observer: dict) -> None:
    seen = merged.setdefault("observations", [])
    for obs in observer.get("observations") or []:
        if obs not in seen:
            seen.append(copy.deepcopy(obs))
    for key, value in observer.items():
        if key in _LIFECYCLE_KEYS or key in ("role", "observations"):
            continue
        merged.setdefault(key, copy.deepcopy(value))


def _merge_entry(
    basename: str,
    owners: list[tuple[str, dict]],
    observers: list[tuple[str, dict]],
    out: MergedSessionManifest,
) -> dict:
    if owners:
        owner_name, owner = _pick_owner(basename, owners, out)
        merged = copy.deepcopy(owner)
    else:
        owner_name = None
        merged = {"basename": basename, "started_at": None, "ended_at": None}
        merged["status"] = UNKNOWN_STATUS
        merged["observed_only"] = True
        merged["role"] = "observer"
    for _, observer in observers:
        _add_observer(merged, observer)
    if owners and not merged.get("observations"):
        merged.pop("observations", None)
    out.provenance[basename] = {
        "owner": owner_name,
        "observers": [name for name, _ in observers],
    }
    return merged


def _merge_top_level(files: list[tuple[str, dict]], out: MergedSessionManifest) -> dict:
    top: dict = {}
    origin: dict[str, str] = {}
    for name, data in files:
        for key, value in data.items():
            if key in ("acquisitions", "sessions"):
                continue
            if key not in top:
                top[key] = copy.deepcopy(value)
                origin[key] = name
            elif top[key] != value:
                msg = (
                    f"{key}: {top[key]!r} in {origin[key]}, {value!r} in {name}; "
                    f"kept {origin[key]}"
                )
                (out.notes if key in _VERSION_KEYS else out.conflicts).append(msg)
    return top


def read_session_manifest(container: str | Path) -> MergedSessionManifest | None:
    """Merge every session manifest file in ``container`` into one view.

    Args:
        container: The session container directory.

    Returns:
        The merged view, or None when the container has no session manifest.
        A single ``session_manifest.yaml`` gives a view equal to that file.
    """
    container = Path(container)
    paths = session_manifest_files(container)
    if not paths:
        return None
    out = MergedSessionManifest(container=container)
    files: list[tuple[str, dict]] = []
    for p in paths:
        try:
            files.append((p.name, _load(p)))
            out.sources.append(p)
        except (OSError, ValueError, yaml.YAMLError) as e:
            out.unreadable.append(f"{p.name}: {e}")
    if not files:
        return out

    top = _merge_top_level(files, out)

    order: list[str] = []
    owners: dict[str, list[tuple[str, dict]]] = {}
    observers: dict[str, list[tuple[str, dict]]] = {}
    for name, data in files:
        for entry in _entries(data):
            bn = str(_basename(entry))
            if bn not in owners:
                order.append(bn)
                owners[bn], observers[bn] = [], []
            (observers if _is_observer(entry) else owners)[bn].append((name, entry))

    top["acquisitions"] = [
        _merge_entry(bn, owners[bn], observers[bn], out) for bn in order
    ]
    out.data = top
    return out


def read_session_manifest_data(container: str | Path) -> dict | None:
    """The merged manifest as a plain dict (the shape of one file), or None."""
    merged = read_session_manifest(container)
    return merged.data if merged is not None else None
