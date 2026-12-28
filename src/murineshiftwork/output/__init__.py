"""Where a run's outputs go: the output connector protocol and the files connector.

- :class:`OutputConnector`: store ``run.json`` and ``bound.json``, record state
  updates as they happen, apply them at the end.
- :class:`FilesConnector`: records beside the session, subject state into the
  config tree's ``state/<subject>.yaml``.
- :func:`apply_subject_state`: the pure state applier with conflict detection.
- :func:`apply_run_state`, :func:`returned_state`: a run's updates applied to a
  document without writing, and the state document a run returns instead of
  writing it.
"""

from murineshiftwork.output.connector import OutputConnector
from murineshiftwork.output.files import FilesConnector
from murineshiftwork.output.run_state import (
    AppliedRunState,
    apply_run_state,
    returned_state,
    state_fragment,
)
from murineshiftwork.output.state_apply import AppliedState, apply_subject_state

__all__ = [
    "AppliedRunState",
    "AppliedState",
    "FilesConnector",
    "OutputConnector",
    "apply_run_state",
    "apply_subject_state",
    "returned_state",
    "state_fragment",
]
