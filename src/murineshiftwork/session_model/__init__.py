"""Models of the files a v3 session writes into its acquisition folder.

| File | Model | Class | Written |
|---|---|---|---|
| ``<base>.msw.session.yaml`` | ``msw.session`` 3.0 | ``Session`` | at start, replaced at end |
| ``<base>.msw.run.json`` | ``msw.run`` 1.0 | ``RunRecord`` | once, before the first trial |
| ``<base>.msw.bound.json`` | ``msw.bound_run`` 1.0 | ``BoundRecord`` | once, after bind |
| ``<base>.msw.trials.jsonl`` | ``msw.trials`` 2.0 | ``TrialsHeader`` + ``Trial`` | header, then one line per row, appended |
| ``<base>.msw.state.jsonl`` | ``msw.state_updates`` 1.0 | ``StateUpdate`` | one line per update, appended |

Every file declares ``model`` and ``schema_version`` (``major.minor``); a reader reads
any minor of its major and keeps fields it does not know. All content is strict JSON:
no NaN, no tuples, string keys only.

Sessions of the v2 era (``msw_format_version: 2``, ``.msw.df.jsonl``) are not read by
these models; ``murineshiftwork.readers`` reads them as before.
"""

from murineshiftwork.session_model._standins import (
    SCHEMA_VERSIONS,
    ClockAnchor,
    Event,
    Reward,
    SchemaVersionError,
    Status,
    TrialTime,
    check_schema_version,
)
from murineshiftwork.session_model.base import (
    DataModel,
    StrictJsonModel,
    VersionedFile,
    check_json_value,
    dumps_line,
    loads_strict,
    strict_json,
)
from murineshiftwork.session_model.run_record import (
    BoundRecord,
    FileRef,
    RunRecord,
    RunRequest,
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
    StateTarget,
    StateUpdate,
    read_state_text,
)
from murineshiftwork.session_model.trial import (
    Hardware,
    Trial,
    TrialsHeader,
    header_line,
    read_trials_text,
    trial_uuid,
)

__all__ = [
    "SCHEMA_VERSIONS",
    "SESSION_FILES",
    "STATE_TARGET_KINDS",
    "BoundRecord",
    "ClockAnchor",
    "ConfigRef",
    "Counts",
    "DataModel",
    "Event",
    "FileRef",
    "Hardware",
    "Reward",
    "RunRecord",
    "RunRequest",
    "SchemaVersionError",
    "Session",
    "SessionIdentity",
    "Software",
    "StateTarget",
    "StateUpdate",
    "Status",
    "StrictJsonModel",
    "Trial",
    "TrialTime",
    "TrialsHeader",
    "VersionedFile",
    "check_json_value",
    "check_schema_version",
    "dumps_line",
    "header_line",
    "loads_strict",
    "read_state_text",
    "read_trials_text",
    "strict_json",
    "trial_uuid",
]
