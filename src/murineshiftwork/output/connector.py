"""The output connector: where a run's records go and who applies its state.

Whoever starts a run owns its outputs. A local ``msw run`` writes files beside the
session and applies state to the config tree it read (:class:`~.files.FilesConnector`);
a server writes to its own store. Both implement this protocol, so the code that runs
a session calls the same four methods in the same order:

1. :meth:`~OutputConnector.store_run` once, before bind: ``run.json``.
2. :meth:`~OutputConnector.store_bound` once, after bind: ``bound.json``.
3. :meth:`~OutputConnector.record_state` for every state update, as it happens, so a
   crash keeps the updates made until then.
4. :meth:`~OutputConnector.apply_state` once, at the end, before the session file's
   end version is written; its :class:`StateApply` goes into that file
   (``state_apply``) and, as warnings, into the run result.

The session file itself is not written through a connector.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol, runtime_checkable

from murineshiftwork.session_model import BoundRecord, RunRecord, StateUpdate
from murineshiftwork.session_model.state import StateApply


@runtime_checkable
class OutputConnector(Protocol):
    """Stores a run's records and applies its state updates."""

    def store_run(self, record: RunRecord) -> str:
        """Store ``run.json`` once; return where it went.

        Raises:
            FileExistsError: (or the store's equivalent) when the run already
                has one.
        """
        ...

    def store_bound(self, record: BoundRecord) -> str:
        """Store ``bound.json`` once; return where it went."""
        ...

    def record_state(self, update: StateUpdate) -> None:
        """Append one state update to the run's record as it happens."""
        ...

    def apply_state(
        self, updates: Sequence[StateUpdate], *, run_id: str, started_at: datetime
    ) -> StateApply:
        """Apply the run's updates to the config store; return what was done."""
        ...
