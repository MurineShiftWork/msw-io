"""Base class of the shared components: frozen, strict JSON, unknown keys refused.

Two readings of one model:

- **Strict** (the default): unknown keys are refused, so a typo in a config file or
  a writer bug fails at validation instead of being dropped.
- **Keep unknown**: validating with ``context={KEEP_UNKNOWN: True}`` keeps unknown
  keys as extra fields and writes them back on dump. Readers of data files use it, so
  a file written by a newer minor schema version reads without loss.

The models are plain JSON data: ``NaN`` and infinities are refused, and no field is a
tuple (JSON has no tuple, and a tuple does not survive a round trip as itself).
"""

from __future__ import annotations

from typing import Any, Final, Self

from pydantic import BaseModel, ConfigDict, ValidationInfo, model_validator

KEEP_UNKNOWN: Final = "keep_unknown"
"""Validation context key: ``True`` keeps unknown keys instead of refusing them."""


def keeps_unknown(info: ValidationInfo) -> bool:
    """Return whether the validation context asks to keep unknown keys."""
    context = info.context
    return bool(isinstance(context, dict) and context.get(KEEP_UNKNOWN))


class Component(BaseModel):
    """A frozen, JSON-only model that refuses unknown keys unless asked to keep them."""

    model_config = ConfigDict(
        extra="allow",
        frozen=True,
        allow_inf_nan=False,
        json_schema_extra={"additionalProperties": False},
    )

    @model_validator(mode="after")
    def _refuse_unknown_keys(self, info: ValidationInfo) -> Self:
        if self.model_extra and not keeps_unknown(info):
            raise ValueError(f"unknown keys: {sorted(self.model_extra)}")
        return self

    def to_json_data(self) -> dict[str, Any]:
        """Return the model as JSON-compatible data (what ``model_dump_json`` writes)."""
        return self.model_dump(mode="json")
