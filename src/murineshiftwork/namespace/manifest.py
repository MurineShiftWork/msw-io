"""Session and acquisition manifest writers.

Manifests are YAML files written progressively during a session, aligned with
the namespace hierarchy (subject > session > acquisition > file):

  session_manifest.yaml     : in the session container; lists acquisitions
  acquisition_manifest.yaml : in the acquisition dir; lists subprotocols (opto)

All write operations are atomic (write temp file, rename). Each manifest is
stamped with ``msw_namespace_version`` (the current spec semver) so a directory
can be identified without relying on its name surviving intact.
"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _namespace_version() -> str:
    """Return the current namespace spec semver (e.g. ``"4.2"``)."""
    from murineshiftwork.namespace.paths import get_msw_builder

    return get_msw_builder().spec.version


def _read_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text()) or {}


class _ManifestDumper(yaml.SafeDumper):
    """Safe dumper that writes tuples as plain lists.

    Manifests are read back with ``yaml.safe_load``, so they must hold plain
    YAML only. The default ``yaml.dump`` tags a tuple as ``!!python/tuple``,
    which ``safe_load`` rejects, making the whole manifest unreadable. A value
    that has no plain representation raises here instead, before the existing
    manifest is replaced.
    """


_ManifestDumper.add_representer(
    tuple, lambda dumper, data: dumper.represent_list(list(data))
)


def _write_yaml(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".yaml.tmp")
    try:
        with tmp.open("w") as f:
            yaml.dump(
                data,
                f,
                Dumper=_ManifestDumper,
                default_flow_style=False,
                allow_unicode=True,
                sort_keys=False,
            )
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(path)


def _deep_merge(base: dict, updates: dict) -> dict:
    """Recursively merge ``updates`` into ``base``: nested dicts are merged, other
    values (including lists) are replaced. Lets callers insert into a metadata
    key-tree without clobbering sibling subtrees.
    """
    for k, v in updates.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_merge(base[k], v)
        else:
            base[k] = v
    return base


# ---------------------------------------------------------------------------
# Session manifest: lives in the session container; lists acquisitions.


def init_session_manifest(session_container: str | Path, session_name: str) -> None:
    """Create session_manifest.yaml in the session container if absent."""
    p = Path(session_container) / "session_manifest.yaml"
    if p.exists():
        return
    _write_yaml(
        p,
        {
            "msw_manifest_version": 1,
            "msw_namespace_version": _namespace_version(),
            "type": "session",
            "session_name": session_name,
            "acquisitions": [],
        },
    )


ACQUISITION_STATUSES = (
    "running",
    "complete",
    "stopped",
    "aborted",
    "interrupted",
    "partial",
    "failed",
)
"""Status vocabulary of a session manifest acquisition entry.

- ``running``: written at start; still there after exit means the process died.
- ``complete``: the task reached its own end (e.g. a trial limit).
- ``stopped``: the operator ended the session (Ctrl-C); the normal end for
  tasks with no trial limit.
- ``aborted``: the task raised and the session was ended on the error.
- ``interrupted``: the process died; set when the next session on the same
  setup finds the stale ``running`` entry.
- ``partial``: camera peers only; some cameras failed, the others recorded.
- ``failed``: camera peers only; no camera recorded.

The writers do not enforce it (``status`` stays a free string); validators do.

An entry with ``location: remote`` (plus e.g. ``host``, ``path``, ``backend``,
set via ``extra``) was recorded on another host and has no local directory.
"""

ACQUISITION_STATUSES_ENDED_OK = ("complete", "stopped", "partial")
"""Statuses of an acquisition that ended with usable data (``partial`` has
data from the cameras that worked)."""

_SESSION_ENTRY_KEYS = frozenset({"basename", "started_at", "ended_at", "status"})


def append_acquisition_to_session(
    session_container: str | Path,
    acquisition_basename: str,
    started_at: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Add an acquisition entry (status=running). Call at TaskProcess init.

    Args:
        session_container: Session container holding session_manifest.yaml.
        acquisition_basename: Basename of the acquisition to register.
        started_at: ISO start time; defaults to now.
        extra: Optional additional keys stored on the entry (e.g.
            ``{"cameras": ["top"]}`` on a video acquisition). They cannot replace
            the standard keys (basename, started_at, ended_at, status). If the
            basename is already registered, these keys are merged into its
            entry. Readers ignore keys they do not know.

    Raises:
        ValueError: If ``extra`` names one of the standard entry keys.
    """
    clash = sorted(_SESSION_ENTRY_KEYS.intersection(extra or {}))
    if clash:
        raise ValueError(f"extra cannot set standard entry keys: {clash}")
    p = Path(session_container) / "session_manifest.yaml"
    data: dict[str, Any] = (
        _read_yaml(p)
        if p.exists()
        else {
            "msw_manifest_version": 1,
            "msw_namespace_version": _namespace_version(),
            "type": "session",
            "acquisitions": [],
        }
    )
    acquisitions = data.setdefault("acquisitions", [])
    existing = next(
        (a for a in acquisitions if a.get("basename") == acquisition_basename), None
    )
    if existing is not None:
        existing.update(extra or {})
    else:
        acquisitions.append(
            {
                "basename": acquisition_basename,
                "started_at": started_at or _now_iso(),
                "ended_at": None,
                "status": "running",
                **(extra or {}),
            }
        )
    _write_yaml(p, data)


def finalize_acquisition_in_session(
    session_container: str | Path,
    acquisition_basename: str,
    status: str = "complete",
    ended_at: str | None = None,
) -> None:
    """Set status and ended_at on an acquisition entry. Call at TaskProcess exit."""
    p = Path(session_container) / "session_manifest.yaml"
    if not p.exists():
        return
    data = _read_yaml(p)
    for a in data.get("acquisitions", []):
        if a.get("basename") == acquisition_basename:
            a["status"] = status
            a["ended_at"] = ended_at or _now_iso()
            break
    _write_yaml(p, data)


OBSERVED_STATUSES = ("recording", "stopped", "unknown")
"""What an observer saw of a peer acquisition when its observation ended.

- ``recording``: the peer was still recording this acquisition.
- ``stopped``: the peer was reachable but no longer recording it.
- ``unknown``: the peer could not be asked.

An observation is not the acquisition's status: only the program that starts and
stops the acquisition (its owner) sets ``status``.
"""

_OBSERVER_KEYS = frozenset({"role", "observations"})


def observe_acquisition_in_session(
    session_container: str | Path,
    acquisition_basename: str,
    observer: str,
    host: str = "",
    observed_from: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """Record that ``observer`` saw a peer acquisition it does not own.

    Used when a run joins a recording that another program started, possibly on
    another host that writes its own session manifest. The rig's manifest then
    lists the recording too.

    A new entry gets ``role: observer`` and no ``status``, ``started_at`` or
    ``ended_at``: those belong to the owner, and stale-session recovery leaves an
    entry without a status alone. If the owner's entry already exists (same
    container on the same machine), the owner's keys are kept and ``extra`` only
    fills keys the entry does not have.

    Each call appends one item to the entry's ``observations``.

    Args:
        session_container: Session container holding session_manifest.yaml.
        acquisition_basename: Basename of the observed acquisition.
        observer: Basename of the observing acquisition.
        host: Name of the machine the observer runs on.
        observed_from: ISO time the observation started; defaults to now.
        extra: Keys describing the peer (e.g. ``backend``, ``location``, ``host``,
            ``path``). They cannot set the standard or observer keys.

    Raises:
        ValueError: If ``extra`` names a standard or observer key.
    """
    clash = sorted((_SESSION_ENTRY_KEYS | _OBSERVER_KEYS).intersection(extra or {}))
    if clash:
        raise ValueError(f"extra cannot set standard or observer keys: {clash}")
    container = Path(session_container)
    p = container / "session_manifest.yaml"
    if not p.exists():
        init_session_manifest(container, container.name)
    data = _read_yaml(p)
    acquisitions = data.setdefault("acquisitions", [])
    entry = next(
        (a for a in acquisitions if a.get("basename") == acquisition_basename), None
    )
    if entry is None:
        entry = {
            "basename": acquisition_basename,
            "started_at": None,
            "ended_at": None,
            "status": None,
            "role": "observer",
        }
        acquisitions.append(entry)
    for k, v in (extra or {}).items():
        entry.setdefault(k, v)
    entry.setdefault("observations", []).append(
        {
            "by": observer,
            "host": host,
            "from": observed_from or _now_iso(),
            "until": None,
            "status": None,
        }
    )
    _write_yaml(p, data)


def end_observation_in_session(
    session_container: str | Path,
    acquisition_basename: str,
    observer: str,
    observed_status: str,
    observed_until: str | None = None,
) -> None:
    """Close ``observer``'s open observation of a peer acquisition.

    Sets ``until`` and the ``status`` the observer saw (one of
    ``OBSERVED_STATUSES``) on the observer's last open observation. Does nothing
    when the manifest, the entry or an open observation is missing.

    Args:
        session_container: Session container holding session_manifest.yaml.
        acquisition_basename: Basename of the observed acquisition.
        observer: Basename of the observing acquisition.
        observed_status: What the observer saw at the end.
        observed_until: ISO time the observation ended; defaults to now.

    Raises:
        ValueError: If ``observed_status`` is not in ``OBSERVED_STATUSES``.
    """
    if observed_status not in OBSERVED_STATUSES:
        raise ValueError(
            f"observed_status {observed_status!r} not in {OBSERVED_STATUSES}"
        )
    p = Path(session_container) / "session_manifest.yaml"
    if not p.exists():
        return
    data = _read_yaml(p)
    entry = next(
        (
            a
            for a in data.get("acquisitions", [])
            if a.get("basename") == acquisition_basename
        ),
        None,
    )
    if entry is None:
        return
    open_items = [
        o
        for o in entry.get("observations") or []
        if o.get("by") == observer and o.get("until") is None
    ]
    if not open_items:
        return
    open_items[-1]["until"] = observed_until or _now_iso()
    open_items[-1]["status"] = observed_status
    _write_yaml(p, data)


# ---------------------------------------------------------------------------
# Acquisition manifest: lives in the acquisition dir; lists subprotocols.


def init_acquisition_manifest(
    acquisition_folder: str | Path,
    acquisition_name: str,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Create acquisition_manifest.yaml in the acquisition dir if absent.

    Args:
        acquisition_folder: Acquisition directory.
        acquisition_name: Acquisition basename.
        metadata: Optional open provenance block written under ``metadata``
            (e.g. ``{"source": "legacy_matlab", "legacy_subject": "..."}``).
    """
    p = Path(acquisition_folder) / "acquisition_manifest.yaml"
    if p.exists():
        return
    data: dict[str, Any] = {
        "msw_manifest_version": 1,
        "msw_namespace_version": _namespace_version(),
        "type": "acquisition",
        "acquisition_name": acquisition_name,
        "subprotocols": [],
    }
    if metadata:
        data["metadata"] = dict(metadata)
    _write_yaml(p, data)


def set_manifest_metadata(manifest_path: str | Path, metadata: dict[str, Any]) -> None:
    """Merge a metadata block into an existing manifest (creates the key if absent).

    Use to stamp provenance (namespace vars, ``source`` flag, legacy ids) onto
    a session_manifest.yaml or acquisition_manifest.yaml after creation.
    """
    p = Path(manifest_path)
    data = _read_yaml(p) if p.exists() else {}
    existing = data.get("metadata")
    data["metadata"] = _deep_merge(
        existing if isinstance(existing, dict) else {}, metadata
    )
    _write_yaml(p, data)


def write_acquisition_manifest_for_ingest(
    acquisition_folder: str | Path,
    acquisition_name: str,
    *,
    metadata: dict[str, Any] | None = None,
    subprotocols: list[dict[str, Any]] | None = None,
) -> Path:
    """Create a current-format acquisition manifest for externally-ingested data.

    Public entry point for an out-of-suite ingest tool that transforms older
    data (e.g. legacy MATLAB sessions) into the MSW namespace: pair the
    transformed ``.msw.df.jsonl`` with the manifest this writes, and the
    standard readers will load it via the manifest-led path. Pass ``metadata``
    with at least ``{"source": "legacy_matlab", ...}`` plus any legacy subject
    ids; the readers surface it as ``MswSession.metadata``.

    Overwrites any existing acquisition_manifest.yaml in the folder.

    Returns:
        The path to the written manifest.
    """
    p = Path(acquisition_folder) / "acquisition_manifest.yaml"
    data: dict[str, Any] = {
        "msw_manifest_version": 1,
        "msw_namespace_version": _namespace_version(),
        "type": "acquisition",
        "acquisition_name": acquisition_name,
        "subprotocols": list(subprotocols) if subprotocols else [],
    }
    if metadata:
        data["metadata"] = dict(metadata)
    _write_yaml(p, data)
    return p


def append_subprotocol(
    acquisition_folder: str | Path,
    name: str,
    filename: str,
    barcode_start: int | None = None,
) -> None:
    """Add a subprotocol entry (status=running). Call before each opto protocol."""
    p = Path(acquisition_folder) / "acquisition_manifest.yaml"
    data: dict[str, Any] = (
        _read_yaml(p)
        if p.exists()
        else {
            "msw_manifest_version": 1,
            "msw_namespace_version": _namespace_version(),
            "type": "acquisition",
            "subprotocols": [],
        }
    )
    protos = data.setdefault("subprotocols", [])
    if not any(sp.get("name") == name for sp in protos):
        protos.append(
            {
                "name": name,
                "file": filename,
                "barcode_start": barcode_start,
                "barcode_end": None,
                "status": "running",
            }
        )
    _write_yaml(p, data)


def finalize_subprotocol(
    acquisition_folder: str | Path,
    name: str,
    barcode_end: int | None = None,
    status: str = "complete",
) -> None:
    """Set barcode_end and status. Call in finally block after each opto protocol."""
    p = Path(acquisition_folder) / "acquisition_manifest.yaml"
    if not p.exists():
        return
    data = _read_yaml(p)
    for sp in data.get("subprotocols", []):
        if sp.get("name") == name:
            sp["barcode_end"] = barcode_end
            sp["status"] = status
            break
    _write_yaml(p, data)


# ---------------------------------------------------------------------------
# Subject manifest: a general key-value YAML in the subject dir (basepath/{subject})
# for records that persist across sessions. This module stays domain-agnostic: it
# provides init + a generic key extender + metadata merge + read. Specific schemas
# (e.g. probe insertions) belong in their own addon packages, which add their keys
# via update_subject_manifest() rather than baking assumptions in here.


SUBJECT_MANIFEST_NAME = "subject_manifest.yaml"


def subject_manifest_path(basepath: str | Path, subject: str) -> Path:
    """Return the subject manifest path: ``{basepath}/{subject}/subject_manifest.yaml``."""
    return Path(basepath) / subject / SUBJECT_MANIFEST_NAME


def subject_dir_for(path: str | Path) -> Path | None:
    """Resolve the subject directory (``basepath/{subject}``) from any session,
    acquisition, or file path beneath it, or from the subject dir itself.

    Returns None if a subject cannot be identified.
    """
    from murineshiftwork.namespace.paths import (
        parse_acquisition_basename,
        parse_subject,
    )

    p = Path(path)
    # From a session/acquisition/file path: parse the subject off the nearest
    # parseable basename, then return the ancestor dir named exactly that subject.
    for anc in (p, *p.parents):
        try:
            subject = parse_acquisition_basename(anc.name)["subject"]
        except Exception:
            continue
        for a2 in (anc, *anc.parents):
            if a2.name == subject:
                return a2
    # Fallback: the path is itself the subject dir (its name is a valid subject,
    # or it already holds a subject_manifest.yaml).
    if (p / SUBJECT_MANIFEST_NAME).exists():
        return p
    try:
        parse_subject(p.name)
        return p
    except Exception:
        return None


def _subject_fields(subject: str) -> dict | None:
    """Structured subject fields (subject_id/animal_id/tag_id) or None if unstructured."""
    from murineshiftwork.namespace.paths import parse_subject

    try:
        parsed = parse_subject(subject)
    except Exception:
        return None
    return {
        "subject_id": parsed["subject_id"],
        "animal_id": parsed["animal_id"],
        "tag_id": parsed["tag_id"],
    }


def _new_subject_manifest(subject: str) -> dict[str, Any]:
    data: dict[str, Any] = {
        "msw_manifest_version": 1,
        "msw_namespace_version": _namespace_version(),
        "type": "subject",
        "subject": subject,
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    fields = _subject_fields(subject)
    if fields:
        data["subject_fields"] = fields
    return data


def _load_or_init_subject(
    subject_dir: str | Path, subject: str | None = None
) -> tuple[Path, dict]:
    p = Path(subject_dir) / SUBJECT_MANIFEST_NAME
    if p.exists():
        return p, _read_yaml(p)
    return p, _new_subject_manifest(subject or Path(subject_dir).name)


def init_subject_manifest(subject_dir: str | Path, subject: str) -> Path:
    """Create subject_manifest.yaml in the subject dir if absent. Returns its path."""
    p = Path(subject_dir) / SUBJECT_MANIFEST_NAME
    if not p.exists():
        _write_yaml(p, _new_subject_manifest(subject))
    return p


def update_subject_manifest(
    subject_dir: str | Path,
    updates: dict[str, Any],
    *,
    subject: str | None = None,
) -> None:
    """Merge arbitrary top-level keys into the subject manifest (creating it if absent).

    The general extension point. This module makes no assumptions about the shape of
    subject-level data: callers (e.g. a probe-insertion addon) own their own keys and
    pass them here. A value replaces any existing key of the same name, so do
    read -> modify -> update to accumulate into a list or nested dict.
    """
    p, data = _load_or_init_subject(subject_dir, subject)
    data.update(updates)
    data["updated_at"] = _now_iso()
    _write_yaml(p, data)


def set_subject_metadata(subject_dir: str | Path, metadata: dict[str, Any]) -> None:
    """Deep-merge a subtree into the subject manifest's open ``metadata`` key-tree.

    The general extension point for addons (probes, opto, ...): insert nested keys
    under ``metadata`` (e.g. ``{"probes": {"insertions": [...]}}``) without clobbering
    sibling subtrees. Dicts merge recursively; lists/scalars replace. Creates the
    manifest if absent.
    """
    p, data = _load_or_init_subject(subject_dir)
    existing = data.get("metadata")
    data["metadata"] = _deep_merge(
        existing if isinstance(existing, dict) else {}, metadata
    )
    data["updated_at"] = _now_iso()
    _write_yaml(p, data)


def read_subject_manifest(subject_dir_or_path: str | Path) -> dict | None:
    """Read the subject manifest resolved from any path beneath the subject dir.

    Returns the parsed manifest, or None if there is none.
    """
    sd = subject_dir_for(subject_dir_or_path)
    if sd is None:
        return None
    p = sd / SUBJECT_MANIFEST_NAME
    return _read_yaml(p) if p.exists() else None
