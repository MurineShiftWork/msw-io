"""Shared typed components of the config and session models.

Defined once and used by every model that needs them:

- units: ``Seconds``, ``Microlitres``, ``Milligrams``, ``Fraction``, and the
  conversions from milliseconds, minutes and percent;
- reward: ``RewardSpec`` (config side), ``RewardLine`` (what a port delivers),
  ``Reward`` (one delivery);
- valve calibration: ``ValveCalibration`` with named points, fit and provenance;
- statuses: the one ``Status`` vocabulary;
- time: ``TrialTime`` (wall time at trial end, Bpod times) and ``Clocks``;
- the version registry: ``model`` + ``schema_version`` per file, ``REGISTRY``.

The models are frozen, refuse unknown keys (unless validated with
``context={KEEP_UNKNOWN: True}``), refuse ``NaN`` and round trip through JSON. Nothing
here imports hardware code.
"""

from murineshiftwork.components.base import KEEP_UNKNOWN, Component
from murineshiftwork.components.calibration import (
    FIT_COEFFICIENTS,
    CalibrationPoint,
    CalibrationProvenance,
    CalibrationSource,
    FitModel,
    ValveCalibration,
    ValveFit,
)
from murineshiftwork.components.registry import (
    BUILTIN_MODULES,
    REGISTRY,
    ModelRegistry,
    RegisteredModel,
    RegistrationError,
    RegistryError,
    SchemaVersion,
    VersionedModel,
    declaration_of,
    load_document,
    lookup,
    read_declaration,
    register,
)
from murineshiftwork.components.reward import (
    Reward,
    RewardBasis,
    RewardLine,
    RewardModality,
    RewardSpec,
    RewardUnit,
    Substance,
)
from murineshiftwork.components.status import (
    ENDED,
    ENDED_OK,
    STATUSES,
    Status,
    check_status,
    is_status,
)
from murineshiftwork.components.timing import (
    CLOCK_BPOD,
    CLOCK_WALL,
    ClockMap,
    ClockMethod,
    ClockName,
    Clocks,
    TrialTime,
)
from murineshiftwork.components.units import (
    RETIRED_SUFFIXES,
    UNIT_SUFFIXES,
    DurationUnit,
    Fraction,
    Microlitres,
    Milligrams,
    Seconds,
    Unit,
    declared_unit,
    migrate_duration,
    ms_to_s,
    percent_to_fraction,
    seconds_key,
    to_seconds,
    unit_mismatches,
)

__all__ = [
    "BUILTIN_MODULES",
    "CLOCK_BPOD",
    "CLOCK_WALL",
    "ENDED",
    "ENDED_OK",
    "FIT_COEFFICIENTS",
    "KEEP_UNKNOWN",
    "REGISTRY",
    "RETIRED_SUFFIXES",
    "STATUSES",
    "UNIT_SUFFIXES",
    "CalibrationPoint",
    "CalibrationProvenance",
    "CalibrationSource",
    "ClockMap",
    "ClockMethod",
    "ClockName",
    "Clocks",
    "Component",
    "DurationUnit",
    "FitModel",
    "Fraction",
    "Microlitres",
    "Milligrams",
    "ModelRegistry",
    "RegisteredModel",
    "RegistrationError",
    "RegistryError",
    "Reward",
    "RewardBasis",
    "RewardLine",
    "RewardModality",
    "RewardSpec",
    "RewardUnit",
    "SchemaVersion",
    "Seconds",
    "Status",
    "Substance",
    "TrialTime",
    "Unit",
    "ValveCalibration",
    "ValveFit",
    "VersionedModel",
    "check_status",
    "declaration_of",
    "declared_unit",
    "is_status",
    "load_document",
    "lookup",
    "migrate_duration",
    "ms_to_s",
    "percent_to_fraction",
    "read_declaration",
    "register",
    "seconds_key",
    "to_seconds",
    "unit_mismatches",
]
