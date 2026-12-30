"""Models of the files a v3 session writes into its acquisition folder.

| File | Model | Class | Written |
|---|---|---|---|
| ``<base>.msw.session.yaml`` | ``msw.session`` 3.0 | ``Session`` | at start, replaced at end |
| ``<base>.msw.run.json`` | ``msw.run`` 1.3 | ``RunRecord`` | once, before the first trial |
| ``<base>.msw.bound.json`` | ``msw.bound_run`` 1.1 | ``BoundRecord`` | once, after bind |
| ``<base>.msw.trials.jsonl`` | ``msw.trials`` 2.0 | ``TrialsHeader`` + ``Trial`` | header, then one line per row, appended |
| ``<base>.msw.state.jsonl`` | ``msw.state_updates`` 1.0 | ``StateUpdate`` | one line per update, appended |

A run returns a ``RunResult`` (``msw.run_result`` 1.1), the same envelope for every
kind of run and wherever it ran.

Every file declares ``model`` and ``schema_version`` (``major.minor``) and its class is
registered in the shared model registry; a reader reads any minor of its major and
keeps fields it does not know. Shared parts (reward, trial time, clocks, statuses) are
the ones in ``murineshiftwork.components``. All content is strict JSON:
no NaN, no tuples, string keys only.

Sessions of the v2 era (``msw_format_version: 2``, ``.msw.df.jsonl``) are not read by
these models; ``murineshiftwork.readers`` reads them as before.
"""

from murineshiftwork.config.request import FileRef, RunRequest
from murineshiftwork.session_model.base import (
    READ_CONTEXT,
    DataModel,
    StrictJsonModel,
    VersionedFile,
    check_json_value,
    dumps_line,
    loads_strict,
    strict_json,
)
from murineshiftwork.session_model.result import (
    STATE_CONFLICT,
    RunMessage,
    RunResult,
    state_conflict_warnings,
)
from murineshiftwork.session_model.run_record import (
    BoundRecord,
    Precheck,
    Prechecks,
    RunRecord,
)
from murineshiftwork.session_model.session import (
    SESSION_FILES,
    ConfigRef,
    Counts,
    Session,
    SessionIdentity,
    Software,
)
from murineshiftwork.session_model.state import (
    STATE_TARGET_KINDS,
    NotApplied,
    ReturnedState,
    StateApply,
    StateConflict,
    StateTarget,
    StateUpdate,
    read_state_text,
)
from murineshiftwork.session_model.trial import (
    Event,
    Hardware,
    Trial,
    TrialsHeader,
    header_line,
    read_trials_text,
    trial_uuid,
)

__all__ = [
    "STATE_CONFLICT",
    "NotApplied",
    "ReturnedState",
    "RunMessage",
    "RunResult",
    "StateApply",
    "StateConflict",
    "state_conflict_warnings",
    "READ_CONTEXT",
    "SESSION_FILES",
    "STATE_TARGET_KINDS",
    "BoundRecord",
    "ConfigRef",
    "Counts",
    "DataModel",
    "Event",
    "FileRef",
    "Hardware",
    "Precheck",
    "Prechecks",
    "RunRecord",
    "RunRequest",
    "Session",
    "SessionIdentity",
    "Software",
    "StateTarget",
    "StateUpdate",
    "StrictJsonModel",
    "Trial",
    "TrialsHeader",
    "VersionedFile",
    "check_json_value",
    "dumps_line",
    "header_line",
    "loads_strict",
    "read_state_text",
    "read_trials_text",
    "strict_json",
    "trial_uuid",
]
