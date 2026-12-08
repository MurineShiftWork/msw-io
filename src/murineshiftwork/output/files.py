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
not kept: it is machine-written. Without a config root, nothing is applied and every
update is reported as not applied.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

import yaml

from murineshiftwork.config import SCHEMA_VERSION, load_config
from murineshiftwork.io import _atomic_write_text
from murineshiftwork.output.state_apply import apply_subject_state
from murineshiftwork.session_model import BoundRecord, RunRecord, StateUpdate
from murineshiftwork.session_model.state import NotApplied, StateApply

RUN_SUFFIX = ".msw.run.json"
BOUND_SUFFIX = ".msw.bound.json"
STATE_SUFFIX = ".msw.state.jsonl"
STATE_DIR = "state"
"""Directory of the config tree that holds machine-written subject state."""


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
        """Apply the run's subject updates to ``state/<subject>.yaml``.

        Updates for other target kinds are reported as not applied: this
        connector writes subject state only.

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
        applied: list[str] = []
        conflicts = []
        not_applied = [
            NotApplied(
                update_uuid=u.update_uuid,
                reason=f"the files connector does not write {u.target.kind} state",
            )
            for u in updates
            if u.target.kind != "subject"
        ]
        document = load_config(self.config_root).document if subjects else None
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
