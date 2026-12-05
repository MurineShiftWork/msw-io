"""Valve calibration: measured open time to volume points, the fit, and provenance.

A calibration belongs to one valve of a box. It records what was measured (named
points, not ``[s, ul]`` pairs), with which substance (viscosity changes the volume a
given open time delivers), when (an aware timestamp), which curve turns a volume into
an open time, and where the record came from.

Fitting the curve needs numeric libraries and stays with the code that drives the
valves; :meth:`ValveCalibration.pairs` gives the points in the pair form that code
takes.
"""

from __future__ import annotations

from typing import Final, Literal, Self

from pydantic import AwareDatetime, Field, model_validator

from murineshiftwork.components.base import Component
from murineshiftwork.components.reward import Substance
from murineshiftwork.components.units import Microlitres, Seconds

FitModel = Literal["exponential", "linear"]
"""Curve of volume over open time: ``a * exp(b * s) + c`` or ``a * s + b``."""

FIT_COEFFICIENTS: Final[dict[str, tuple[str, ...]]] = {
    "exponential": ("a", "b", "c"),
    "linear": ("a", "b"),
}
"""Coefficient names of each fit model."""

CalibrationSource = Literal["procedure", "manual", "migrated"]
"""How a calibration was made: by the calibration procedure, entered by hand, or
carried over from an older config by the migration."""


class CalibrationPoint(Component):
    """One measurement: the valve open for ``open_s`` delivered ``volume_ul``."""

    open_s: Seconds
    volume_ul: Microlitres


class ValveFit(Component):
    """The curve fitted to the points.

    Attributes:
        model: the fit model.
        coefficients: fitted coefficients by name, when stored; they can always be
            recomputed from the points.
        r2: coefficient of determination of the fit, when stored.
    """

    model: FitModel = "exponential"
    coefficients: dict[str, float] | None = None
    r2: float | None = Field(default=None, le=1)

    @model_validator(mode="after")
    def _coefficient_names(self) -> Self:
        expected = set(FIT_COEFFICIENTS[self.model])
        if self.coefficients is not None and set(self.coefficients) != expected:
            raise ValueError(
                f"{self.model} fit takes coefficients {sorted(expected)}, "
                f"got {sorted(self.coefficients)}"
            )
        return self


class CalibrationProvenance(Component):
    """Where a calibration record came from.

    Attributes:
        source: ``procedure``, ``manual`` or ``migrated``.
        run_id: id of the run that measured it, for ``procedure``.
        operator: who made or entered it.
        note: free text.
    """

    source: CalibrationSource
    run_id: str | None = None
    operator: str | None = None
    note: str | None = None


class ValveCalibration(Component):
    """The calibration of one valve.

    Attributes:
        substance: what flowed through the valve when it was measured.
        measured_at: when it was measured, with a time zone.
        points: the measurements, in the order taken.
        fit: the curve used to turn a volume into an open time.
        provenance: where the record came from.
    """

    substance: Substance
    measured_at: AwareDatetime
    points: list[CalibrationPoint] = Field(min_length=1)
    fit: ValveFit = Field(default_factory=ValveFit)
    provenance: CalibrationProvenance

    def pairs(self) -> list[list[float]]:
        """Return the points as ``[open_s, volume_ul]`` lists."""
        return [[p.open_s, p.volume_ul] for p in self.points]

    @classmethod
    def from_pairs(
        cls,
        pairs: list[list[float]],
        *,
        substance: str,
        measured_at: AwareDatetime,
        provenance: CalibrationProvenance,
        fit: ValveFit | None = None,
    ) -> ValveCalibration:
        """Build a calibration from ``[open_s, volume_ul]`` pairs (the older form)."""
        points = []
        for pair in pairs:
            if len(pair) != 2:
                raise ValueError(f"a point is [open_s, volume_ul], got {pair!r}")
            points.append(CalibrationPoint(open_s=pair[0], volume_ul=pair[1]))
        return cls(
            substance=substance,
            measured_at=measured_at,
            points=points,
            fit=fit or ValveFit(),
            provenance=provenance,
        )
