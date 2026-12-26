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

import hashlib
import json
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
        points_sha256: :func:`points_sha256` of the points the coefficients were
            fitted to; stored with them, so a calibration whose points changed
            after the fit is refused instead of using a curve for other points.
    """

    model: FitModel = "exponential"
    coefficients: dict[str, float] | None = None
    r2: float | None = Field(default=None, le=1)
    points_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def _coefficient_names(self) -> Self:
        expected = set(FIT_COEFFICIENTS[self.model])
        if self.coefficients is not None and set(self.coefficients) != expected:
            raise ValueError(
                f"{self.model} fit takes coefficients {sorted(expected)}, "
                f"got {sorted(self.coefficients)}"
            )
        if (self.coefficients is None) != (self.points_sha256 is None):
            raise ValueError(
                "coefficients and points_sha256 are stored together: the hash names "
                "the points the coefficients were fitted to"
            )
        return self


def points_sha256(points: list[CalibrationPoint]) -> str:
    """sha256 of the points as ``[[open_s, volume_ul], ...]`` JSON, in their order."""
    pairs = [[float(p.open_s), float(p.volume_ul)] for p in points]
    text = json.dumps(pairs, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(text.encode()).hexdigest()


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

    @model_validator(mode="after")
    def _fit_matches_points(self) -> Self:
        stored = self.fit.points_sha256
        if stored is not None and stored != points_sha256(self.points):
            raise ValueError(
                "the points changed after the fit was stored (fit.points_sha256 does "
                "not match them); refit the calibration"
            )
        return self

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
