"""Stand-ins for the shared components this package needs before they exist.

Each name here is a minimal, permissive version of a shared component (units, reward,
time and clocks, the version registry) that is built separately. When the shared
components package lands, these are replaced by imports from it and this module goes.
Nothing outside ``murineshiftwork.session_model`` should import from here.

The status vocabulary is not a stand-in: it is the existing acquisition status list.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field

from murineshiftwork.namespace.manifest import ACQUISITION_STATUSES

# --------------------------------------------------------------------- statuses


def _check_status(value: str) -> str:
    if value not in ACQUISITION_STATUSES:
        raise ValueError(
            f"status {value!r} is not one of {', '.join(ACQUISITION_STATUSES)}"
        )
    return value


Status = Annotated[str, AfterValidator(_check_status)]
"""An acquisition status from the one shared list (``ACQUISITION_STATUSES``)."""

# ------------------------------------------------------------- version registry

SCHEMA_VERSIONS: dict[str, str] = {
    "msw.session": "3.0",
    "msw.trials": "2.0",
    "msw.state_updates": "1.0",
    "msw.run": "1.0",
    "msw.bound_run": "1.0",
}
"""File model name to the ``major.minor`` schema version this package writes."""

_VERSION = re.compile(r"^(\d+)\.(\d+)$")


class SchemaVersionError(ValueError):
    """A file declares a model this package does not know, or another major version."""


def check_schema_version(model: str, version: str) -> None:
    """Check that ``version`` of ``model`` is readable by the models here.

    A reader reads its own major version at any minor: minors only add optional
    fields, and unknown fields are kept. Another major needs its era reader.

    Raises:
        SchemaVersionError: unknown model, malformed version, or another major.
    """
    if model not in SCHEMA_VERSIONS:
        raise SchemaVersionError(f"unknown file model {model!r}")
    match = _VERSION.match(str(version))
    if match is None:
        raise SchemaVersionError(
            f"{model}: schema_version {version!r} is not '<major>.<minor>'"
        )
    ours = SCHEMA_VERSIONS[model].split(".")[0]
    if match.group(1) != ours:
        raise SchemaVersionError(
            f"{model}: schema_version {version} has major {match.group(1)}, "
            f"these models read major {ours} only"
        )


# ------------------------------------------------------------ reward, time, events


class _Component(BaseModel):
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)


class Reward(_Component):
    """One reward delivered on a trial, as commanded (stand-in).

    ``port`` names the port it was delivered at, since rewards may differ per port.
    """

    modality: Literal["liquid", "solid"]
    substance: str
    amount: float = Field(ge=0)
    unit: Literal["ul", "mg", "count"]
    basis: Literal["commanded", "measured"] = "commanded"
    port: int | str | None = None


class Event(_Component):
    """A task event: what happened, when, on which clock (stand-in).

    ``data`` holds the event's own fields (a poke's port, a changed setting's path
    and values).
    """

    name: str
    t: float
    clock: str = "bpod"
    data: dict[str, Any] = Field(default_factory=dict)


class TrialTime(_Component):
    """When a trial happened (stand-in).

    ``end_wall`` is the PC wall time taken at trial end, with its zone. The Bpod
    times are seconds on the Bpod clock; the session's ``clocks`` map them to wall
    time.
    """

    end_wall: AwareDatetime
    start_bpod: float | None = None
    end_bpod: float | None = None


class ClockAnchor(_Component):
    """Maps a clock to wall time: clock value ``at`` was wall time ``wall`` (stand-in)."""

    at: float
    wall: AwareDatetime
