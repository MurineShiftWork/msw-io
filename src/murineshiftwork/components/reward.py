"""Reward: what a task asks to deliver, and what a trial delivered.

- :class:`RewardSpec` is the config side: an amount with its unit
  (``{amount: 2.0, unit: ul}``), in place of keys such as ``reward_amount_ul``.
- :class:`RewardLine` is what a port's line delivers: modality and substance. It is a
  fact of the box, and the source of a trial reward's substance.
- :class:`Reward` is the record of one delivery: spec plus line, the basis of the
  amount and the port. A trial with rewards at several ports carries one record per
  port.

``basis`` says where the amount comes from. ``commanded`` is the amount the task asked
for, turned into a valve open time through the calibration; nothing measures the
delivered amount today. ``measured`` is reserved for when something does.
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from murineshiftwork.components.base import Component

RewardUnit = Literal["ul", "mg", "count"]
"""Unit of a reward amount: microlitres, milligrams, or a count of items (pellets)."""

RewardModality = Literal["liquid", "solid"]

RewardBasis = Literal["commanded", "measured"]

Substance = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, to_lower=True)
]
"""Name of what is delivered (``water``, ``milkshake``); stored in lower case."""


class RewardSpec(Component):
    """An amount of reward with its unit.

    Attributes:
        amount: how much, in ``unit``; a ``count`` is a whole number.
        unit: ``ul``, ``mg`` or ``count``.
    """

    amount: float = Field(ge=0)
    unit: RewardUnit

    @model_validator(mode="after")
    def _whole_count(self) -> Self:
        if self.unit == "count" and not float(self.amount).is_integer():
            raise ValueError(f"a count must be a whole number, got {self.amount}")
        return self


class RewardLine(Component):
    """What a port delivers: its modality and substance."""

    modality: RewardModality
    substance: Substance


class Reward(RewardLine, RewardSpec):
    """One reward record: what was delivered, how much, at which port, on what basis.

    Attributes:
        modality: ``liquid`` or ``solid``.
        substance: what was delivered.
        amount, unit: the amount (see :class:`RewardSpec`).
        basis: ``commanded`` (asked for, through the calibration) or ``measured``.
        port: the port that delivered it, when known.
    """

    basis: RewardBasis = "commanded"
    port: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _unit_fits_modality(self) -> Self:
        if self.modality == "solid" and self.unit == "ul":
            raise ValueError("a solid reward is not measured in ul")
        return self

    @classmethod
    def from_parts(
        cls,
        line: RewardLine,
        spec: RewardSpec,
        *,
        port: int | None = None,
        basis: RewardBasis = "commanded",
    ) -> Reward:
        """Build a reward record from a port's line and a task's spec."""
        return cls(
            modality=line.modality,
            substance=line.substance,
            amount=spec.amount,
            unit=spec.unit,
            basis=basis,
            port=port,
        )
