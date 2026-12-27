"""The files connector: run records beside the session, state into the config tree.

Files, all in the session's acquisition folder and named after its basename:

| Role | File | Written |
|---|---|---|
| ``run`` | ``<base>.msw.run.json`` | once, atomically (temp file, fsync, replace) |
| ``bound`` | ``<base>.msw.bound.json`` | once, atomically |
| ``state`` | ``<base>.msw.state.jsonl`` | created on the first update, then appended |

**Write once.** ``run.json`` and ``bound.json`` are refused when they exist: a run
record describes one run and is never rewritten.

**Append only.** Each state update is one ``write(line + "\\n")`` followed by flush
and fsync, in append mode; nothing seeks, truncates or rewrites. A crash leaves a
valid prefix and at most one cut last line, which readers drop. The file is created
exclusively, so a second connector for the same session cannot interleave lines, and
each update must carry this run's id and the next ``seq``.

**State.** :meth:`FilesConnector.apply_state` loads the config tree, applies the
subject's updates to its merged ``state`` branch
(:func:`~murineshiftwork.output.state_apply.apply_subject_state`) and writes the whole
branch to ``state/<subject>.yaml`` atomically. That file is a fragment rooted at
``subjects:`` and is loaded after ``subjects/``, so it wins over any state in the
subject file and the next load sees exactly the branch written. Comments in it are
not kept: it is machine-written. The load, merge and write run under one OS file lock
per config root (``state/.lock``), so runs ending together on one tree, or on a shared
one, each find the other's result when they re-read the tree and none is lost. ``state/.lock`` is an untracked runtime file: config repos should
ignore it. Without a config root, nothing is applied and every update is reported
as not applied.

**Calibrations.** Valve calibrations (target ``box``, its machine as ``id``) are
applied by :func:`~murineshiftwork.output.calibration_apply.apply_box_calibrations`
and written to ``state/machines.<machine>.yaml``, a fragment rooted at ``machines:``
holding only the calibrations msw wrote. It is loaded after ``machines/``, so a
written calibration replaces the one in the machine file. The valve must exist in
the machine's box.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from collections.abc import Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from murineshiftwork.config import SCHEMA_VERSION, load_config
from murineshiftwork.io import _atomic_write_text
from murineshiftwork.output.calibration_apply import apply_box_calibrations
from murineshiftwork.output.state_apply import apply_subject_state
from murineshiftwork.session_model import BoundRecord, RunRecord, StateUpdate
from murineshiftwork.session_model.state import NotApplied, StateApply, StateConflict

RUN_SUFFIX = ".msw.run.json"
BOUND_SUFFIX = ".msw.bound.json"
STATE_SUFFIX = ".msw.state.jsonl"
STATE_DIR = "state"
"""Directory of the config tree that holds machine-written subject state."""
LOCK_NAME = ".lock"
"""Guard file in ``state/``; the loader reads only ``.yaml`` files, so it ignores it."""
_LOCK_TIMEOUT_S = 30.0


class FilesConnector:
    """Writes run records beside a session and applies state to a config tree.

    Args:
        session_dir: the session's acquisition folder; must exist.
        basename: the acquisition basename the files are named after.
        config_root: the config tree the run was resolved from, where subject
            state is applied; ``None`` to apply nothing.
    """

    def __init__(
        self,
        session_dir: str | Path,
        basename: str,
        *,
        config_root: str | Path | None = None,
    ) -> None:
        self.session_dir = Path(session_dir)
        self.basename = basename
        self.config_root = None if config_root is None else Path(config_root)
        self._next_seq = 0
        self._run_id: str | None = None

    @property
    def files(self) -> dict[str, str]:
        """Role to file name in the session folder, for the session file's ``files``."""
        return {
            "run": self.basename + RUN_SUFFIX,
            "bound": self.basename + BOUND_SUFFIX,
            "state": self.basename + STATE_SUFFIX,
        }

    def path(self, role: str) -> Path:
        """Return the path of the file with ``role``."""
        return self.session_dir / self.files[role]

    def store_run(self, record: RunRecord) -> str:
        """Write ``run.json`` once.

        Raises:
            FileExistsError: when the file exists.
        """
        return self._write_once("run", record.to_json())

    def store_bound(self, record: BoundRecord) -> str:
        """Write ``bound.json`` once.

        Raises:
            FileExistsError: when the file exists.
        """
        return self._write_once("bound", record.to_json())

    def record_state(self, update: StateUpdate) -> None:
        """Append one update as a line, flushed and synced before returning.

        Raises:
            FileExistsError: on the first update, when the file exists already.
            ValueError: for an update of another run or out of ``seq`` order.
        """
        if self._run_id is not None and update.run_id != self._run_id:
            raise ValueError(
                f"state update of run {update.run_id} in the record of {self._run_id}"
            )
        if update.seq != self._next_seq:
            raise ValueError(
                f"state update seq {update.seq}, expected {self._next_seq}"
            )
        mode = "x" if self._next_seq == 0 else "a"
        with self.path("state").open(mode, encoding="utf-8", newline="\n") as f:
            f.write(update.to_line() + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._run_id = update.run_id
        self._next_seq += 1

    def apply_state(
        self, updates: Sequence[StateUpdate], *, run_id: str, started_at: datetime
    ) -> StateApply:
        """Apply the run's subject updates to ``state/<subject>.yaml`` and its
        valve calibrations to ``state/machines.<machine>.yaml``.

        Updates for other target kinds are reported as not applied.

        Raises:
            ConfigError: when the config tree does not load.
            ValueError: as :func:`apply_subject_state`.
        """
        if self.config_root is None:
            return StateApply(
                not_applied=[
                    NotApplied(update_uuid=u.update_uuid, reason="no config store")
                    for u in updates
                ]
            )
        subjects = sorted(
            {u.target.name for u in updates if u.target.kind == "subject"}
        )
        boxes = sorted(
            {
                (u.target.id or "", u.target.name)
                for u in updates
                if u.target.kind == "box"
            }
        )
        applied: list[str] = []
        conflicts: list[StateConflict] = []
        not_applied = [
            NotApplied(
                update_uuid=u.update_uuid,
                reason=f"the files connector does not write {u.target.kind} state",
            )
            for u in updates
            if u.target.kind not in ("subject", "box")
        ]
        with _state_lock(self.config_root):
            return self._apply_locked(
                updates,
                run_id,
                started_at,
                subjects,
                boxes,
                applied,
                conflicts,
                not_applied,
            )

    def _apply_locked(
        self,
        updates: Sequence[StateUpdate],
        run_id: str,
        started_at: datetime,
        subjects: list[str],
        boxes: list[tuple[str, str]],
        applied: list[str],
        conflicts: list[StateConflict],
        not_applied: list[NotApplied],
    ) -> StateApply:
        """The load, apply and write of :meth:`apply_state`; the caller holds the lock."""
        assert self.config_root is not None
        document = load_config(self.config_root).document if subjects or boxes else None
        for machine, box in boxes:
            own = [
                u
                for u in updates
                if u.target.kind == "box"
                and u.target.name == box
                and (u.target.id or "") == machine
            ]
            assert document is not None
            known = document.machines.get(machine)
            box_doc = known.boxes.get(box) if known is not None else None
            missing = [
                u
                for u in own
                if box_doc is None
                or _valve_of(u) not in {str(n) for n in box_doc.valves}
            ]
            not_applied += [
                NotApplied(
                    update_uuid=u.update_uuid,
                    reason=f"no valve {_valve_of(u)} in box {box!r} of machine "
                    f"{machine!r}",
                )
                for u in missing
            ]
            own = [u for u in own if u not in missing]
            if not own or box_doc is None:
                continue
            current = {
                str(n): v.calibration.model_dump(mode="json", exclude_none=True)
                for n, v in box_doc.valves.items()
                if v is not None and v.calibration is not None
            }
            done = apply_box_calibrations(current, own, run_id=run_id)
            if done.result.applied:
                self._write_calibrations(
                    machine,
                    box,
                    {
                        _valve_of(u): done.calibrations[_valve_of(u)]
                        for u in own
                        if u.update_uuid in done.result.applied
                    },
                )
            applied += done.result.applied
            conflicts += done.result.conflicts
            not_applied += done.result.not_applied
        for subject in subjects:
            own = [
                u
                for u in updates
                if u.target.kind == "subject" and u.target.name == subject
            ]
            assert document is not None
            if subject not in document.subjects:
                not_applied += [
                    NotApplied(update_uuid=u.update_uuid, reason="unknown subject")
                    for u in own
                ]
                continue
            state = document.subjects[subject].state.model_dump(
                mode="json", exclude_none=True
            )
            done = apply_subject_state(
                state, own, subject=subject, run_id=run_id, started_at=started_at
            )
            if done.result.applied:
                self._write_state(subject, done.state)
            applied += done.result.applied
            conflicts += done.result.conflicts
            not_applied += done.result.not_applied
        return StateApply(applied=applied, conflicts=conflicts, not_applied=not_applied)

    def _write_once(self, role: str, text: str) -> str:
        path = self.path(role)
        if path.exists():
            raise FileExistsError(f"{path} exists; a run record is written once")
        _atomic_write_text(path, text + "\n")
        return str(path)

    def _write_calibrations(
        self, machine: str, box: str, calibrations: dict[str, object]
    ) -> None:
        """Add calibrations to the machine's fragment, keeping what it holds."""
        assert self.config_root is not None
        directory = self.config_root / STATE_DIR
        directory.mkdir(exist_ok=True)
        path = directory / f"machines.{machine}.yaml"
        fragment: dict[str, Any] = {}
        if path.is_file():
            fragment = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        fragment["schema_version"] = SCHEMA_VERSION
        valves = (
            fragment.setdefault("machines", {})
            .setdefault(machine, {})
            .setdefault("boxes", {})
            .setdefault(box, {})
            .setdefault("valves", {})
        )
        for valve, calibration in calibrations.items():
            valves.setdefault(_valve_key(valve), {})["calibration"] = calibration
        text = "# Written by msw from calibration runs; not edited by hand.\n"
        text += yaml.safe_dump(fragment, sort_keys=False, allow_unicode=True)
        _atomic_write_text(path, text)

    def _write_state(self, subject: str, state: dict[str, object]) -> None:
        assert self.config_root is not None
        directory = self.config_root / STATE_DIR
        directory.mkdir(exist_ok=True)
        fragment = {
            "schema_version": SCHEMA_VERSION,
            "subjects": {subject: {"state": state}},
        }
        text = "# Written by msw from the runs' state updates; not edited by hand.\n"
        text += yaml.safe_dump(fragment, sort_keys=False, allow_unicode=True)
        _atomic_write_text(directory / f"{subject}.yaml", text)


@contextlib.contextmanager
def _state_lock(root: Path) -> Iterator[None]:
    """Hold the OS lock of the config root's state files (``<root>/state/.lock``).

    Raises:
        TimeoutError: when another process keeps it for ``_LOCK_TIMEOUT_S``.
    """
    directory = root / STATE_DIR
    directory.mkdir(exist_ok=True)
    path = directory / LOCK_NAME
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + _LOCK_TIMEOUT_S
        delay = 0.001
        while not _try_lock(fd):
            if time.monotonic() > deadline:
                raise TimeoutError(
                    f"{path}: another run kept the state lock for "
                    f"{_LOCK_TIMEOUT_S:.0f} s; try again"
                )
            time.sleep(delay)
            delay = min(delay * 2, 0.05)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def _try_lock(fd: int) -> bool:
    if sys.platform.startswith("win"):
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
        except OSError:
            return False
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _unlock(fd: int) -> None:
    if sys.platform.startswith("win"):
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


def _valve_of(update: StateUpdate) -> str:
    from murineshiftwork.output.calibration_apply import calibration_valve

    return calibration_valve(update)


def _valve_key(valve: str) -> int | str:
    """Valve numbers are integers in the tree; keep them so on write."""
    return int(valve) if valve.isdigit() else valve
