"""Quantities with a declared unit, and the conversions the config migration needs.

Canonical units: durations in seconds (floats, keys end in ``_s``), liquid volumes in
microlitres (``_ul``), masses in milligrams (``_mg``), probabilities and other shares
as fractions from 0 to 1 (never percent).

A quantity's unit is declared by its type, not by its key: ``Seconds`` carries a
:class:`Unit` marker that shows up as ``x-unit`` in the JSON Schema, so a consumer that
reads the schema knows the unit without parsing key names. Keys keep their suffix as a
reminder; :func:`unit_mismatches` checks that suffix and declared unit agree, and that
no field uses a retired suffix (``_ms``, ``_min``, ``_pct``).
"""

from __future__ import annotations

import math
import types
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Any, Final, Literal, Union, get_args, get_origin

from pydantic import BaseModel, Field, GetJsonSchemaHandler
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema


@dataclass(frozen=True)
class Unit:
    """Marks a numeric type with its unit; adds ``x-unit`` to the JSON Schema."""

    symbol: str

    def __get_pydantic_json_schema__(
        self, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        schema = handler(core_schema)
        schema["x-unit"] = self.symbol
        return schema


Seconds = Annotated[float, Field(ge=0, allow_inf_nan=False), Unit("s")]
"""A duration or a time on a clock, in seconds."""

Microlitres = Annotated[float, Field(ge=0, allow_inf_nan=False), Unit("ul")]
"""A liquid volume in microlitres."""

Milligrams = Annotated[float, Field(ge=0, allow_inf_nan=False), Unit("mg")]
"""A mass in milligrams."""

Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False), Unit("1")]
"""A share or probability from 0 to 1 (never percent)."""

UNIT_SUFFIXES: Final[dict[str, str]] = {"_s": "s", "_ul": "ul", "_mg": "mg"}
"""Key suffix to the unit a field with that suffix must declare."""

RETIRED_SUFFIXES: Final = ("_ms", "_min", "_pct", "_percent")
"""Key suffixes of units that are no longer used; the migration converts them."""

DurationUnit = Literal["ms", "s", "min", "h"]

_SECONDS_PER: Final[dict[str, Decimal]] = {
    "ms": Decimal("0.001"),
    "s": Decimal(1),
    "min": Decimal(60),
    "h": Decimal(3600),
}

_DURATION_SUFFIXES: Final[dict[str, DurationUnit]] = {"_ms": "ms", "_min": "min"}


def _number(value: Any, what: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"{what} must be a number, got {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{what} must be finite, got {value!r}")
    # str() gives the shortest text of a float, so 1.1 ms converts to 0.0011 s exactly
    # as written instead of carrying the binary error of 1.1 into the result.
    return Decimal(str(value))


def to_seconds(value: float, unit: DurationUnit) -> float:
    """Convert a duration to seconds.

    Raises:
        TypeError: for a value that is not a number (``bool`` included).
        ValueError: for a negative or non-finite value; a negative duration is a
            sentinel that the migration has to replace explicitly.
    """
    number = _number(value, "duration")
    if number < 0:
        raise ValueError(f"duration must not be negative, got {value!r}")
    return float(number * _SECONDS_PER[unit])


def ms_to_s(value: float) -> float:
    """Convert milliseconds to seconds."""
    return to_seconds(value, "ms")


def percent_to_fraction(value: float) -> float:
    """Convert a percentage (0 to 100) to a fraction (0 to 1).

    Raises:
        ValueError: for a value outside 0 to 100.
    """
    number = _number(value, "percentage")
    if not 0 <= number <= 100:
        raise ValueError(f"percentage must be from 0 to 100, got {value!r}")
    return float(number / 100)


def seconds_key(key: str) -> str:
    """Return the ``_s`` key for a key with a retired duration suffix.

    ``bit_duration_ms`` becomes ``bit_duration_s``; a key without such a suffix is
    returned unchanged.
    """
    for suffix in _DURATION_SUFFIXES:
        if key.endswith(suffix) and len(key) > len(suffix):
            return key[: -len(suffix)] + "_s"
    return key


def migrate_duration(key: str, value: float) -> tuple[str, float]:
    """Rename a ``_ms`` or ``_min`` key to ``_s`` and convert its value.

    Keys without a retired duration suffix come back unchanged, with their value.
    """
    for suffix, unit in _DURATION_SUFFIXES.items():
        if key.endswith(suffix) and len(key) > len(suffix):
            return seconds_key(key), to_seconds(value, unit)
    return key, value


def _declared_units(annotation: Any) -> set[str]:
    """The units declared anywhere in a type annotation (through unions and lists)."""
    found: set[str] = set()
    origin = get_origin(annotation)
    if origin is Annotated:
        base, *metadata = get_args(annotation)
        found.update(m.symbol for m in metadata if isinstance(m, Unit))
        found |= _declared_units(base)
    elif origin in (Union, types.UnionType, list, dict):
        for arg in get_args(annotation):
            found |= _declared_units(arg)
    return found


def declared_unit(model: type[BaseModel], field: str) -> str | None:
    """Return the unit a model field declares, or ``None`` if it declares none."""
    info = model.model_fields[field]
    units = {m.symbol for m in info.metadata if isinstance(m, Unit)}
    units |= _declared_units(info.annotation)
    if len(units) > 1:
        raise TypeError(f"{model.__name__}.{field} declares several units: {units}")
    return units.pop() if units else None


def unit_mismatches(model: type[BaseModel]) -> list[str]:
    """Return the fields of ``model`` whose key suffix and declared unit disagree.

    A field with a unit suffix must declare that unit; a field may not use a retired
    suffix. Fields without a suffix may declare any unit or none.
    """
    problems: list[str] = []
    for name in model.model_fields:
        unit = declared_unit(model, name)
        for suffix in RETIRED_SUFFIXES:
            if name.endswith(suffix):
                problems.append(f"{model.__name__}.{name}: retired suffix {suffix}")
        for suffix, expected in UNIT_SUFFIXES.items():
            if name.endswith(suffix) and unit != expected:
                problems.append(
                    f"{model.__name__}.{name}: suffix {suffix} but unit {unit!r}"
                )
    return problems
