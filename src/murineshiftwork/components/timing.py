"""Trial times and the clocks they are on.

Every timestamp names its clock. A trial carries two kinds of time:

- ``end_wall``: the PC wall time, taken when the trial ended, with a time zone;
- ``start_bpod`` and ``end_bpod``: the Bpod's trial start and end, in seconds on the
  Bpod clock (from the Bpod session start), as the Bpod reported them.

Wall time is read at the trial end because that is when the PC receives the trial
from the Bpod; the Bpod times are exact for the trial, the wall time ties it to the
calendar. A session's :class:`Clocks` says how each clock maps to wall time,
``wall = origin_wall + rate * t``: taken from the PC clock when the clock started
(``method: start``), or fitted to pairs of clock and wall times such as the trials'
``(end_bpod, end_wall)`` (``method: fit``).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Annotated, Final, Literal, Self

from pydantic import (
    AwareDatetime,
    ConfigDict,
    Field,
    RootModel,
    StringConstraints,
    model_validator,
)

from murineshiftwork.components.base import Component
from murineshiftwork.components.units import Seconds

CLOCK_WALL: Final = "wall"
"""The reference clock: PC wall time. It is never a key of :class:`Clocks`."""

CLOCK_BPOD: Final = "bpod"
"""The Bpod state machine clock."""

ClockName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]

ClockMethod = Literal["start", "fit"]


class TrialTime(Component):
    """When a trial happened, on the PC and the Bpod clocks.

    Attributes:
        end_wall: PC wall time at the trial end.
        start_bpod: trial start on the Bpod clock, in s.
        end_bpod: trial end on the Bpod clock, in s.
    """

    end_wall: AwareDatetime
    start_bpod: Seconds
    end_bpod: Seconds

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end_bpod < self.start_bpod:
            raise ValueError(
                f"end_bpod {self.end_bpod} is before start_bpod {self.start_bpod}"
            )
        return self


class ClockMap(Component):
    """How one clock maps to wall time: ``wall = origin_wall + rate * t``.

    Attributes:
        origin_wall: wall time at ``t = 0`` on this clock.
        rate: wall seconds per clock second.
        method: ``start`` (origin read from the PC clock when the clock started,
            rate 1) or ``fit`` (fitted to pairs of clock and wall times).
        max_residual_s: largest distance of a fitted pair from the line, for ``fit``.
    """

    origin_wall: AwareDatetime
    rate: float = Field(default=1.0, gt=0)
    method: ClockMethod = "start"
    max_residual_s: Seconds | None = None

    def to_wall(self, t: float) -> datetime:
        """Return the wall time of time ``t`` (in s) on this clock."""
        return self.origin_wall + timedelta(seconds=self.rate * t)

    @classmethod
    def fit(cls, pairs: Sequence[Sequence[float | datetime]]) -> ClockMap:
        """Fit a clock map to ``(t, wall)`` pairs by least squares.

        Raises:
            ValueError: with fewer than two distinct clock times, or a naive wall time.
        """
        points: list[tuple[float, datetime]] = []
        for pair in pairs:
            t, wall = pair
            if not isinstance(wall, datetime) or wall.tzinfo is None:
                raise ValueError(f"wall time must be an aware datetime, got {wall!r}")
            if not isinstance(t, int | float):
                raise ValueError(f"clock time must be a number, got {t!r}")
            points.append((float(t), wall))
        if len({t for t, _ in points}) < 2:
            raise ValueError("a clock fit needs at least two distinct clock times")
        ref = points[0][1]
        ts = [t for t, _ in points]
        ws = [(w - ref).total_seconds() for _, w in points]
        n = len(points)
        mean_t, mean_w = sum(ts) / n, sum(ws) / n
        cov = sum((t - mean_t) * (w - mean_w) for t, w in zip(ts, ws, strict=True))
        var = sum((t - mean_t) ** 2 for t in ts)
        rate = cov / var
        offset = mean_w - rate * mean_t
        residual = max(
            abs(w - (offset + rate * t)) for t, w in zip(ts, ws, strict=True)
        )
        return cls(
            origin_wall=ref + timedelta(seconds=offset),
            rate=rate,
            method="fit",
            max_residual_s=residual,
        )


class Clocks(RootModel[dict[ClockName, ClockMap]]):
    """A session's clocks: clock name to its mapping to wall time."""

    model_config = ConfigDict(frozen=True)

    @model_validator(mode="after")
    def _no_wall(self) -> Self:
        if CLOCK_WALL in self.root:
            raise ValueError(f"{CLOCK_WALL!r} is the reference clock, not a mapping")
        return self

    def to_wall(self, clock: str, t: float) -> datetime:
        """Return the wall time of time ``t`` on ``clock``.

        Raises:
            KeyError: if the session has no mapping for ``clock``.
        """
        return self.root[clock].to_wall(t)
