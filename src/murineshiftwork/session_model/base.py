"""Strict JSON values and file declarations shared by every session file model.

Every value these models hold must survive a JSON round trip unchanged, so the
validators refuse what JSON cannot carry instead of encoding it: NaN and infinite
floats, tuples and sets, and mapping keys that are not strings. A writer that holds
such values (a raw hardware export) converts them first with ``strict_json``.

Unknown fields are kept (``extra="allow"``): a newer writer's minor version adds
optional fields, and an older reader passes them through instead of dropping them.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Any, ClassVar, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, model_validator

from murineshiftwork.session_model._standins import (
    SchemaVersionError,
    check_schema_version,
)


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not valid strict JSON")


def loads_strict(text: str | bytes) -> Any:
    """Parse JSON text, refusing ``NaN``, ``Infinity`` and ``-Infinity``.

    Raises:
        ValueError: on invalid or non-strict JSON.
    """
    return json.loads(text, parse_constant=_refuse_constant)


def dumps_line(value: Any) -> str:
    """Return ``value`` as one line of compact JSON (no NaN, UTF-8 kept as is)."""
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def check_json_value(value: Any, where: str = "") -> None:
    """Raise ``ValueError`` if ``value`` would not survive a JSON round trip.

    Pydantic models, datetimes and dates pass: their fields are typed and they
    serialise to JSON strings that the models parse back.
    """
    if value is None or isinstance(value, (str, bool, int, BaseModel, datetime, date)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{where or 'value'}: {value} is not valid strict JSON")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{where or 'mapping'}: key {key!r} is not a string")
            check_json_value(item, f"{where}/{key}")
        return
    if isinstance(value, list):
        for i, item in enumerate(value):
            check_json_value(item, f"{where}/{i}")
        return
    raise ValueError(
        f"{where or 'value'}: {type(value).__name__} is not a JSON type; "
        "convert it with strict_json() first"
    )


def strict_json(value: Any) -> Any:
    """Convert ``value`` to plain strict JSON data.

    Tuples, sets and numpy arrays become lists, numpy scalars become Python numbers,
    NaN and infinite floats become ``None``, mapping keys become strings. This is
    how a raw export (Bpod's state tuples and NaN for unvisited states) is stored
    without a custom encoding.
    """
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(k): strict_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [strict_json(v) for v in value]
    tolist = getattr(value, "tolist", None)  # numpy arrays and scalars
    if callable(tolist):
        return strict_json(tolist())
    raise TypeError(f"{type(value).__name__} has no JSON form")


def _check_uuid(value: str) -> str:
    UUID(value)
    return value


UuidStr = Annotated[str, AfterValidator(_check_uuid)]
"""A UUID kept as its string form, checked to parse."""


class DataModel(BaseModel):
    """Base of every block: unknown fields kept, no NaN in typed float fields."""

    model_config = ConfigDict(extra="allow", allow_inf_nan=False)


class StrictJsonModel(DataModel):
    """A model that is written whole (a file or a line): checks its input is strict JSON."""

    @model_validator(mode="before")
    @classmethod
    def _strict_json_input(cls, data: Any) -> Any:
        check_json_value(data)
        return data


class VersionedFile(StrictJsonModel):
    """A file or line that declares its model and schema version.

    Subclasses set ``model`` to a literal with the file model's name and default
    ``schema_version`` to the version written. Reading accepts any minor of the
    same major (see ``check_schema_version``).
    """

    MODEL: ClassVar[str]

    model: str
    schema_version: str

    @model_validator(mode="after")
    def _check_declaration(self) -> Self:
        check_schema_version(self.model, self.schema_version)
        return self

    @classmethod
    def check_declaration(cls, data: Any) -> None:
        """Check the ``model`` and ``schema_version`` of raw data before validating it.

        Raises:
            SchemaVersionError: not this model, or another major version.
        """
        if not isinstance(data, Mapping):
            raise SchemaVersionError(f"{cls.MODEL}: expected a mapping")
        if data.get("model") != cls.MODEL:
            raise SchemaVersionError(
                f"expected model {cls.MODEL!r}, got {data.get('model')!r}"
            )
        check_schema_version(cls.MODEL, data.get("schema_version", ""))

    @classmethod
    def from_data(cls, data: Any) -> Self:
        """Validate parsed data after checking its declaration.

        Raises:
            SchemaVersionError: not this model, or another major version.
            pydantic.ValidationError: the data does not match the model.
        """
        cls.check_declaration(data)
        return cls.model_validate(data)

    def to_data(self) -> dict[str, Any]:
        """Return the model as plain JSON data, every declared field present."""
        return self.model_dump(mode="json")
