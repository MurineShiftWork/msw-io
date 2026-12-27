"""The settings envelope: the keys core owns, their types and where each may be set.

Every level's ``settings`` (machine, setup, task, mode, subject, run, and the package
defaults) is a partial envelope: any key may be absent, a ``null`` clears the level
below, and the inherit marker keeps it. The top-level keys are closed: core's keys
below, plus ``tasks.<t>`` and ``procedures.<p>`` (one block per task or procedure,
owned by the task package) and ``hooks.<name>`` (core reads ``phase`` and
``enabled``; the rest belongs to the hook's plugin).

``by_task.<t>`` scopes core keys to one task at the setup level: a setup whose
tasks record different cameras, or whose sequence task alone takes a longer
barcode, sets them there. The block merges right after the setup's own settings
when task ``<t>`` runs, so it is still the setup level (above the machine, below
the task, mode, subject and run). It holds only the core keys a task reads at run
time (``barcode``, ``cameras``, ``sound``); a task's own keys already have their
per-task home in ``tasks.<t>``. A key core does not know is an
error, so a typo fails at load instead of being ignored.

Each key also says at which levels it may be set (:data:`ALLOWED_LEVELS`). The table
starts permissive (every level a current config writes the key at) and narrows per
key where a plan decides it; a key set at a level it is not allowed at is an error
at load and at resolve.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Annotated, Any, Final, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    PositiveFloat,
    PositiveInt,
    StrictBool,
    ValidationError,
    field_validator,
)

from murineshiftwork.components.calibration import FitModel
from murineshiftwork.config.merge import is_inherit

SettingsLevel = Literal[
    "defaults", "machine", "setup", "task", "mode", "subject", "run"
]
"""The levels that hold a settings envelope."""


class _Partial(BaseModel):
    """A settings block: every field optional, unknown keys refused, no type
    coercion (a quoted ``"7"`` is a string, not a number)."""

    model_config = ConfigDict(extra="forbid", strict=True)


class BarcodeSettings(_Partial):
    """The sync barcode a task sends at session start and end."""

    enabled: bool | None = None
    bits: PositiveInt | None = None
    bit_duration_s: PositiveFloat | None = None
    init_duration_s: PositiveFloat | None = None
    tolerance: NonNegativeFloat | None = None


class CameraRecord(_Partial):
    """Whether a run records video, and with which camera units."""

    video: bool | None = None
    cameras: list[str] | None = None


class CameraSettings(_Partial):
    """Camera behaviour of a run; the cameras themselves are machine devices."""

    failure: Literal["raise", "continue", "abort"] | None = None
    record: CameraRecord | None = None


class SoundCue(_Partial):
    """One sound a task plays (``sound.<use>``); the speaker is the setup's device."""

    enabled: bool | None = None
    kind: Literal["tone", "noise"] | None = None
    frequency_hz: PositiveFloat | None = None
    duration_s: PositiveFloat | None = None
    amplitude: Annotated[float, Field(ge=0.0, le=1.0)] | None = None


HookPhase = Literal["pre_task", "post_task"]


class HookSettings(BaseModel):
    """A hook's block: core reads ``phase`` and ``enabled``; the plugin owns the rest.

    ``phase`` is one phase or a list of them: a hook listed for both runs at the start
    and at the end of the session (one instance per phase).
    """

    model_config = ConfigDict(extra="allow")

    phase: HookPhase | list[HookPhase] | None = None
    enabled: StrictBool | None = None
    """``true`` or ``false`` only: ``"false"``, ``"no"`` or ``0`` are refused, not read as on."""

    @field_validator("phase")
    @classmethod
    def _phases_listed_once(
        cls, value: HookPhase | list[HookPhase] | None
    ) -> HookPhase | list[HookPhase] | None:
        if isinstance(value, list) and (not value or len(set(value)) != len(value)):
            raise ValueError("phase list must name each phase once and not be empty")
        return value


class CalibrationPolicy(_Partial):
    """How valve calibrations are fitted and when they count as stale."""

    fit_model: FitModel | None = None
    stale_days: PositiveInt | None = None


class TaskScopedSettings(_Partial):
    """Core keys a setup sets for one task only (``by_task.<task>``)."""

    barcode: BarcodeSettings | None = None
    cameras: CameraSettings | None = None
    sound: dict[str, SoundCue] | None = None


class SettingsEnvelope(_Partial):
    """One level's settings. Task and procedure blocks are checked by their owner."""

    barcode: BarcodeSettings | None = None
    cameras: CameraSettings | None = None
    sound: dict[str, SoundCue] | None = None
    hooks: dict[str, HookSettings] | None = None
    calibration_policy: CalibrationPolicy | None = None
    tasks: dict[str, dict[str, Any]] | None = None
    procedures: dict[str, dict[str, Any]] | None = None
    by_task: dict[str, TaskScopedSettings] | None = None


BY_TASK: Final = "by_task"
"""The settings key of task-scoped core keys (``by_task.<task>``)."""

BY_TASK_LEVELS: Final = frozenset({"setup"})
"""Levels that may scope core keys to a task."""

_ALL: Final[frozenset[str]] = frozenset(
    ("defaults", "machine", "setup", "task", "mode", "subject", "run")
)

ALLOWED_LEVELS: Final[Mapping[tuple[str, ...], frozenset[str]]] = {
    ("barcode",): frozenset({"defaults", "setup", "task", "mode", "run"}),
    ("cameras", "failure"): frozenset({"defaults", "setup", "task", "run"}),
    ("cameras", "record"): frozenset(
        {"defaults", "setup", "task", "mode", "subject", "run"}
    ),
    ("sound",): frozenset({"defaults", "setup", "task", "mode", "subject", "run"}),
    ("hooks",): frozenset({"defaults", "machine", "setup", "task", "mode"}),
    ("calibration_policy",): frozenset({"defaults", "machine", "setup", "task"}),
    ("tasks",): frozenset({"defaults", "setup", "task", "mode", "subject", "run"}),
    ("procedures",): frozenset({"defaults", "machine", "setup", "run"}),
}
"""Levels at which each key may be set, by key path; the longest matching path
applies. A path not listed takes its parent's entry; every top-level key is listed."""

HOOK_ENABLED_LEVELS: Final = frozenset({"subject", "run"})
"""Levels that may switch a hook on or off (``hooks.<name>.enabled``) and nothing more."""


def _strip(value: Any) -> Any:
    """``value`` without inherit markers, which keep the level below and type nothing."""
    if isinstance(value, Mapping):
        return {k: _strip(v) for k, v in value.items() if not is_inherit(v)}
    if isinstance(value, list):
        return [_strip(v) for v in value if not is_inherit(v)]
    return value


def check_envelope(value: Mapping[str, Any]) -> None:
    """Validate one level's settings against the envelope.

    Raises:
        ValueError: naming every key that is unknown or of the wrong type.
    """
    if "task" in value:
        raise ValueError(
            "settings.task is not a settings key: task settings go under "
            "settings.tasks.<task name>"
        )
    try:
        SettingsEnvelope.model_validate(_strip(value))
    except ValidationError as exc:
        problems = "; ".join(
            f"settings.{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in exc.errors()
        )
        raise ValueError(problems) from None


def allowed_levels(path: tuple[str, ...]) -> frozenset[str]:
    """The levels at which the settings key ``path`` may be set."""
    for n in range(len(path), 0, -1):
        found = ALLOWED_LEVELS.get(path[:n])
        if found is not None:
            return found
    return _ALL


def _leaves(value: Any, path: tuple[str, ...]) -> Iterator[tuple[str, ...]]:
    # An empty mapping sets nothing: it is what an inherit marker leaves behind
    # once the file merge drops it, so it is never a key set at the level.
    if isinstance(value, Mapping):
        for key, sub in value.items():
            yield from _leaves(sub, (*path, str(key)))
    else:
        yield path


def level_problem_keys(
    settings: Mapping[str, Any], level: str
) -> list[tuple[tuple[str, ...], str]]:
    """``(key path, message)`` for every key set at a level that may not set it."""
    out: list[tuple[tuple[str, ...], str]] = []
    for path in _leaves(settings, ()):
        if not path:
            continue
        if path[0] == BY_TASK:
            # the block is the setup level for one task: its keys follow their own
            # rules at that level, and only a setup may scope them
            inner = path[2:]
            if level not in BY_TASK_LEVELS:
                out.append(
                    (
                        path,
                        f"settings.{'.'.join(path)} cannot be set at level {level!r}"
                        f" (by_task is a setup's: allowed: "
                        f"{', '.join(sorted(BY_TASK_LEVELS))})",
                    )
                )
            elif inner and level not in allowed_levels(inner):
                out.append(
                    (
                        path,
                        f"settings.{'.'.join(path)}: {'.'.join(inner)} cannot be "
                        f"set at level {level!r}",
                    )
                )
            continue
        if path[0] == "hooks" and level in HOOK_ENABLED_LEVELS:
            if len(path) == 3 and path[2] == "enabled":
                continue
            out.append(
                (
                    path,
                    f"settings.{'.'.join(path)} cannot be set at level {level!r}: "
                    "a subject or run may only set hooks.<name>.enabled",
                )
            )
            continue
        allowed = allowed_levels(path)
        if level not in allowed:
            out.append(
                (
                    path,
                    f"settings.{'.'.join(path)} cannot be set at level {level!r} "
                    f"(allowed: {', '.join(sorted(allowed))})",
                )
            )
    return out


def level_problems(settings: Mapping[str, Any], level: str) -> list[str]:
    """Keys of ``settings`` set at a level that may not set them, one line each."""
    return [message for _, message in level_problem_keys(settings, level)]


def check_levels(settings: Mapping[str, Any], level: str, where: str = "") -> None:
    """Raise when ``settings`` sets a key at a level that may not set it.

    Raises:
        ValueError: listing every such key.
    """
    problems = level_problems(settings, level)
    if problems:
        prefix = f"{where}: " if where else ""
        raise ValueError(prefix + "; ".join(problems))
