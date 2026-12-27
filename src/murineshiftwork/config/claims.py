"""Claims on the config tree: core's paths and the installed plugins', in one set.

The claim rules come from :mod:`msw_plugin_api.sections`; this module applies them
to a document. Core claims the settings envelope's sections and a camera group's
own fields, so a plugin claiming one of them is a conflict like any other.

Sections at a plugin extension point are checked where their value is final:

- A machine's camera group ``settings`` and ``services.<name>`` are written at
  one level, so :func:`check_document` validates them when the tree loads.
- ``settings.hooks.<name>`` and ``settings.tasks.<task>`` can be set at several
  levels, so :func:`check_settings` validates the merged value at resolve. A hook
  model sees the block without ``phase`` and ``enabled``, which core reads; a
  disabled hook is not checked and uses no claim.

A conflict on a path the tree uses, or a section its claimant refuses, is an error.
A section nobody installed claims is opaque: a warning here, an error at bind.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Final, Literal

from msw_plugin_api.sections import (
    CORE_OWNER,
    ClaimSet,
    SectionClaim,
    discover_config_sections,
)
from pydantic import RootModel, ValidationError

from murineshiftwork.config.settings import (
    ALLOWED_LEVELS,
    BarcodeSettings,
    CalibrationPolicy,
    CameraSettings,
    SoundCue,
    allowed_levels,
)

HOOK_CORE_KEYS: Final = ("phase", "enabled")
"""Keys of a hook block that core reads; the rest belongs to the hook's claimant."""


class _Sounds(RootModel[dict[str, SoundCue]]):
    """``settings.sound``: one cue per use."""


class _Any(RootModel[Any]):
    """A core field whose model is its section's (the camera group's)."""


def _levels(key: str) -> frozenset[str]:
    """Every level some key of the section may be set at."""
    path = tuple(key.split("."))
    below = [v for k, v in ALLOWED_LEVELS.items() if k[: len(path)] == path]
    return frozenset().union(*below) if below else allowed_levels(path)


def core_claims() -> tuple[SectionClaim, ...]:
    """Core's own claims: the typed settings sections and a camera group's fields."""
    out = [
        SectionClaim(f"settings.{key}", model, levels=_levels(key), owner=CORE_OWNER)
        for key, model in (
            ("barcode", BarcodeSettings),
            ("calibration_policy", CalibrationPolicy),
            ("sound", _Sounds),
        )
    ]
    out.append(
        SectionClaim(
            "settings.cameras",
            CameraSettings,
            levels=_levels("cameras"),
            owner=CORE_OWNER,
        )
    )
    out += [
        SectionClaim(
            f"devices.*[type=cameras].groups.*.{field}", _Any, owner=CORE_OWNER
        )
        for field in ("name", "backend", "role", "record", "units")
    ]
    return tuple(out)


def claim_set(installed: ClaimSet | None = None) -> ClaimSet:
    """The installed plugins' claims (discovered when not given) plus core's."""
    plugins = discover_config_sections() if installed is None else installed
    return plugins.with_claims(core_claims())


@dataclass(frozen=True)
class ClaimFinding:
    """One result of checking a section against the claims.

    Attributes:
        severity: ``error`` refuses the config; ``warning`` is reported only.
        where: dotted path of the section in the document.
        message: what is wrong, naming the claimant where there is one.
        code: ``claim-conflict``, ``claim-invalid``, ``unclaimed`` or
            ``entry-point``.
        claimant: the claim's ``owner version (entry point)``, if one applies.
    """

    severity: Literal["error", "warning"]
    where: str
    message: str
    code: str = ""
    claimant: str | None = None

    def __str__(self) -> str:
        return f"{self.where}: {self.message}"


def entity_sections(
    machine: Mapping[str, Any], *, empty_groups: bool = False
) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Yield ``(path in the machine, value)`` for every extension-point section.

    A camera group without ``settings`` is yielded with ``{}`` when ``empty_groups``
    is set: its backend's claim still has a say on what an empty block means.
    """
    for name, device in (machine.get("devices") or {}).items():
        if not isinstance(device, Mapping) or device.get("type") != "cameras":
            continue
        for i, group in enumerate(device.get("groups") or []):
            if not isinstance(group, Mapping):
                continue
            if "settings" in group:
                yield ("devices", name, "groups", str(i), "settings"), group["settings"]
            elif empty_groups:
                yield ("devices", name, "groups", str(i), "settings"), {}
    for name, service in (machine.get("services") or {}).items():
        yield ("services", name), service


def check_document(document: Mapping[str, Any], claims: ClaimSet) -> list[ClaimFinding]:
    """Check every machine's camera group settings and services against the claims.

    ``document`` is the merged document as data (JSON form).
    """
    findings = [
        ClaimFinding(
            "warning",
            f"entry point {p.name}",
            f"{p.entry_point}: {p.message}",
            "entry-point",
        )
        for p in claims.problems
    ]
    for machine_name, machine in (document.get("machines") or {}).items():
        view = _with_empty_settings(machine)
        for keys, value in entity_sections(machine, empty_groups=True):
            where = ".".join(("machines", machine_name, *keys))
            if _absent_and_unclaimed(claims, machine, view, keys):
                continue
            findings += _check(claims, view, keys, value, where)
    return findings


def _with_empty_settings(machine: Mapping[str, Any]) -> dict[str, Any]:
    """The machine with ``settings: {}`` added to each camera group lacking it, so a
    claim's path (which names ``settings``) finds the group."""
    devices = {}
    for name, device in (machine.get("devices") or {}).items():
        if isinstance(device, Mapping) and device.get("type") == "cameras":
            device = {
                **device,
                "groups": [
                    {"settings": {}, **g} if isinstance(g, Mapping) else g
                    for g in device.get("groups") or []
                ],
            }
        devices[name] = device
    return {**machine, "devices": devices}


def _absent_and_unclaimed(
    claims: ClaimSet,
    machine: Mapping[str, Any],
    view: Mapping[str, Any],
    keys: tuple[str, ...],
) -> bool:
    """Whether ``keys`` is a camera group without settings that no claim covers
    (nothing to validate, and not worth an ``unclaimed`` warning)."""
    if keys[0] != "devices":
        return False
    group = machine["devices"][keys[1]]["groups"][int(keys[3])]
    return "settings" not in group and not claims.find(view, keys)


def _disabled(block: Any) -> bool:
    """Whether a merged hook block is switched off, so nothing runs it."""
    return isinstance(block, Mapping) and block.get("enabled") is False


def check_settings(
    settings: Mapping[str, Any], claims: ClaimSet, where: str = "settings"
) -> list[ClaimFinding]:
    """Check a run's merged hook and task blocks against their claimants.

    A task block without a claimant is left to the task's own model, so only an
    unclaimed hook is reported. A hook whose merged ``enabled`` is false is not
    run, so it needs no claim and is skipped.
    """
    findings: list[ClaimFinding] = []
    doc = {"settings": settings}
    for name, block in (settings.get("hooks") or {}).items():
        if _disabled(block):
            continue
        own = (
            {k: v for k, v in block.items() if k not in HOOK_CORE_KEYS}
            if isinstance(block, Mapping)
            else block
        )
        findings += _check(
            claims, doc, ("settings", "hooks", name), own, f"{where}.hooks.{name}"
        )
    for name, block in (settings.get("tasks") or {}).items():
        keys = ("settings", "tasks", name)
        if claims.find(doc, keys):
            findings += _check(claims, doc, keys, block, f"{where}.tasks.{name}")
    return findings


def file_fields(
    claims: ClaimSet, machine: Mapping[str, Any], keys: tuple[str, ...]
) -> tuple[str, ...]:
    """The file fields the one claimant of a section declares; none if unclaimed."""
    found = claims.find(machine, keys)
    return found[0].file_fields if len(found) == 1 else ()


def _check(
    claims: ClaimSet,
    doc: Mapping[str, Any],
    keys: tuple[str, ...],
    value: Any,
    where: str,
) -> list[ClaimFinding]:
    conflicts = claims.conflicts_at(doc, keys)
    if conflicts:
        return [
            ClaimFinding("error", where, c.message, "claim-conflict") for c in conflicts
        ]
    found = claims.find(doc, keys)
    if not found:
        return [
            ClaimFinding(
                "warning",
                where,
                "no installed package claims this section; it is not validated",
                "unclaimed",
            )
        ]
    claim = found[0]
    try:
        claim.model.model_validate(value)
    except ValidationError as exc:
        detail = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or '(section)'}: {e['msg']}"
            for e in exc.errors()
        )
        message = f"{claim.claimant}: {detail}"
    except Exception as exc:  # noqa: BLE001 - a claimant's model may raise anything
        message = f"{claim.claimant}: {exc}"
    else:
        return []
    return [ClaimFinding("error", where, message, "claim-invalid", claim.claimant)]


def used_claims(
    claims: ClaimSet, machine: Mapping[str, Any], settings: Mapping[str, Any]
) -> list[SectionClaim]:
    """The plugin claims on sections a run holds: its devices' groups, the
    machine's services, and its hook and task blocks."""
    found: list[SectionClaim] = []
    view = _with_empty_settings(machine)
    for keys, _ in entity_sections(machine, empty_groups=True):
        found += claims.find(view, keys)
    doc = {"settings": settings}
    for section in ("hooks", "tasks"):
        for name, block in (settings.get(section) or {}).items():
            if section == "hooks" and _disabled(block):
                continue
            found += claims.find(doc, ("settings", section, name))
    out: list[SectionClaim] = []
    for claim in found:
        if claim.owner != CORE_OWNER and all(claim is not c for c in out):
            out.append(claim)
    return out


def run_claims_sha256(used: list[SectionClaim]) -> str:
    """Hash of the claims a run was validated with: core's and the ones it used."""
    return _claims_sha256(tuple(used))


@cache
def _claims_sha256(used: tuple[SectionClaim, ...]) -> str:
    # Claims are frozen and their models fixed for the process; the hash renders
    # every model's JSON schema, too costly to repeat for each resolved run.
    return ClaimSet.build([*core_claims(), *used]).claims_sha256()
