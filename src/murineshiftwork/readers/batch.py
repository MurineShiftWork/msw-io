"""Batch loading API for MSW sessions.

Public surface:
  load_session(session_dir)           -> MswSession
  load_acquisition(acquisition_dir)   -> list[MswSession]
  load_subject(subject_dir)           -> list[MswSession]
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml

from murineshiftwork.io.text import read_text
from murineshiftwork.namespace.manifest_merge import read_session_manifest_data
from murineshiftwork.readers.camera import detect_camera_backend
from murineshiftwork.readers.models import MswSession
from murineshiftwork.readers.session import read_session_data

log = logging.getLogger(__name__)


def _parse_identity(session_dir: Path) -> dict:
    from murineshiftwork.namespace.paths import parse_acquisition_basename
    from murineshiftwork.readers.namespace import _infer_session_basename

    basename = _infer_session_basename(session_dir) or session_dir.name
    try:
        info = parse_acquisition_basename(basename)
        return {
            "basename": basename,
            "subject": info["subject"],
            "datetime_str": info["datetime_str"],
            "task": info["task"] or info["acq_type"],
            "acq_type": info["acq_type"],
        }
    except Exception:
        return {
            "basename": basename,
            "subject": "",
            "datetime_str": "",
            "task": "",
            "acq_type": "",
        }


def _parse_session_container(session_dir: Path) -> dict:
    """Extract session_type from the parent container name."""
    from murineshiftwork.namespace.paths import get_msw_builder

    try:
        groups = get_msw_builder().validate_path_level(
            "session", session_dir.parent.name, {}
        )
        st = groups.get("session_type") or ""
        # Pre-migration containers used "session_task" naming; ignore the prefix.
        if st.startswith("session_"):
            return {"session_type": ""}
        return {"session_type": st}
    except Exception:
        return {"session_type": ""}


def load_session(
    session_dir,
    *,
    acquisition_name: str | None = None,
    acquisition_dir: Path | None = None,
) -> MswSession:
    """Read one session directory and return a structured MswSession.

    Args:
        session_dir: Path to the session directory (the innermost directory
            containing MSW artifact files).
        acquisition_name: Optional name of the parent acquisition container.
            Set automatically by ``load_acquisition``.
        acquisition_dir: Optional path to the parent acquisition container.
            Set automatically by ``load_acquisition``.

    Returns:
        Populated ``MswSession`` with all available artifacts loaded.

    Raises:
        ValueError: If no recognised MSW files are found in ``session_dir``.
    """
    session_dir = Path(session_dir)
    raw = read_session_data(session_dir)
    identity = _parse_identity(session_dir)
    container = _parse_session_container(session_dir)

    return MswSession(
        session_dir=session_dir,
        basename=identity["basename"],
        subject=identity["subject"],
        datetime_str=identity["datetime_str"],
        task=identity["task"],
        acq_type=identity.get("acq_type", ""),
        session_type=container["session_type"],
        namespace_version=raw.get("namespace_version"),
        artifact_format=raw["artifact_format"],
        msw_version=raw.get("msw_version", ""),
        df=raw.get("df"),
        settings_task=raw.get("settings.task"),
        settings_process=raw.get("settings.process"),
        settings_stage=raw.get("settings.stage"),
        settings_ephys=raw.get("settings.ephys"),
        subprotocols=raw.get("subprotocols"),
        metadata=raw.get("metadata"),
        is_complete=raw.get("is_complete_session", False),
        is_ephys=raw.get("is_ephys_session", False),
        acquisition_name=acquisition_name,
        acquisition_dir=acquisition_dir,
    )


def load_acquisition(acquisition_dir) -> list[MswSession]:
    """Load all sessions inside a single acquisition container directory.

    Reads ``acquisition_manifest.yaml`` if present; otherwise discovers
    session directories by name pattern (``__`` separator).  Sessions are
    returned sorted by ``datetime_str``.

    Args:
        acquisition_dir: Path to the acquisition container (a directory whose
            children are individual session directories).

    Returns:
        List of ``MswSession`` objects, sorted chronologically.  Directories
        that cannot be parsed are logged and skipped.
    """
    acquisition_dir = Path(acquisition_dir)
    acquisition_name = acquisition_dir.name

    # Disk is the source of truth; the manifest is a metadata overlay that may
    # be incomplete (old sessions predate camera registration, a crash can
    # leave an acquisition unregistered). Union the manifest-listed dirs with
    # every "__" child dir on disk so an unregistered acquisition is not
    # dropped. The manifest still seeds order/known entries first.
    session_dirs: list[Path] = []
    seen: set[str] = set()

    manifest = read_session_manifest_data(acquisition_dir)
    if manifest is None:
        manifest_path = acquisition_dir / "acquisition_manifest.yaml"
        if manifest_path.exists():
            manifest = yaml.safe_load(read_text(manifest_path)) or {}
    if manifest:
        entries = manifest.get("acquisitions") or manifest.get("sessions") or []
        for s in entries:
            name = s.get("basename") or s.get("session_dir")
            if name and name not in seen and (acquisition_dir / name).is_dir():
                seen.add(name)
                session_dirs.append(acquisition_dir / name)
    for d in sorted(acquisition_dir.iterdir()):
        # Discover by the __ namespace separator OR by recognised content, so
        # legacy acquisitions whose names predate __ are still found.
        if (
            d.is_dir()
            and d.name not in seen
            and ("__" in d.name or _has_session_files(d))
        ):
            seen.add(d.name)
            session_dirs.append(d)

    sessions = []
    for sd in session_dirs:
        # Camera acquisitions (video_flir/video_rce) are not behavioural
        # sessions; they load via readers.load_camera_acquisition. Skip them
        # here so they are not mis-read as empty MswSessions.
        if detect_camera_backend(sd) is not None:
            continue
        # Skip dirs with no recognised MSW files (current or legacy): they are
        # not acquisitions, so do not attempt to read them. Every dir that does
        # hold recognised files IS attempted, including legacy formats.
        if not _has_session_files(sd):
            log.debug("load_acquisition: skipping non-acquisition dir %s", sd)
            continue
        try:
            sess = load_session(
                sd,
                acquisition_name=acquisition_name,
                acquisition_dir=acquisition_dir,
            )
            sessions.append(sess)
        except Exception as exc:
            log.warning("load_acquisition: skipping %s: %s", sd, exc)

    sessions.sort(key=lambda s: s.datetime_str)
    return sessions


def _has_session_files(directory: Path) -> bool:
    from murineshiftwork.readers.namespace import test_is_recognized_msw_file

    try:
        return any(
            test_is_recognized_msw_file(f) for f in directory.iterdir() if f.is_file()
        )
    except PermissionError:
        return False


def load_subject(subject_dir) -> list[MswSession]:
    """Load all sessions under a subject directory.

    Walks one level of subdirectories.  Direct session directories (containing
    MSW artifact files) are loaded with ``load_session``; subdirectories that
    look like acquisition containers are loaded with ``load_acquisition``.
    Sessions are returned sorted by ``datetime_str``.

    Args:
        subject_dir: Path to the subject root directory.

    Returns:
        List of ``MswSession`` objects across all acquisitions, sorted
        chronologically.  Unreadable directories are logged and skipped.
    """
    subject_dir = Path(subject_dir)
    sessions: list[MswSession] = []

    for child in sorted(subject_dir.iterdir()):
        if not child.is_dir():
            continue
        if _has_session_files(child):
            try:
                sessions.append(load_session(child))
            except Exception as exc:
                log.warning("load_subject: skipping %s: %s", child, exc)
        else:
            nested_sessions = [
                d for d in child.iterdir() if d.is_dir() and "__" in d.name
            ]
            if nested_sessions:
                sessions.extend(load_acquisition(child))

    sessions.sort(key=lambda s: s.datetime_str)
    return sessions
