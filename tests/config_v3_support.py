"""Shared helpers for the config v3 tests: the example tree and a resolve shortcut."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from msw_plugin_api.sections import ClaimSet, SectionClaim
from pydantic import BaseModel, ConfigDict

from murineshiftwork.config import (
    LoadedConfig,
    Provenance,
    Resolution,
    ResolvedRun,
    RunRequest,
    load_yaml,
    merge_fragments,
    resolve,
)
from murineshiftwork.config.merge import from_pointer, to_pointer

DATA = Path(__file__).parent / "data"
TREE = DATA / "config_v3"
GOLDEN = DATA / "config_v3_golden"

RUN_ID = "00000000-0000-4000-8000-000000000001"
S1 = "prj001_m0001"
S2 = "prj002_m0002"
PS = "task_b"

# Pinned so payload hashes do not change with the installed msw-io version.
PACKAGES = {"msw-io": "0.0.0", "task-package": "1.0.0"}

# Level 0: stand-in for the task packages' own defaults and code versions.
PACKAGE_DEFAULTS: dict[str, dict[str, Any]] = {
    "task_a": {
        "barcode": {"bit_duration_s": 0.035, "bits": 20},
        "sound": {"reward": {"kind": "noise", "duration_s": 0.2, "amplitude": 0.15}},
        "tasks": {
            "task_a": {
                "curriculum": {"enabled": False},
                "reward_perturbation": {"enabled": False},
                "reward": {"amount_ul": 3.0},
            }
        },
    },
    PS: {
        "barcode": {"bit_duration_s": 0.035, "bits": 20},
        "cameras": {"record": {"video": False}},
        "tasks": {PS: {"n_max_trials": 1500}},
    },
}
TASK_VERSIONS = {"task_a": 3, PS: 2}


def request(setup: str, subject: str, task: str, **kw: Any) -> RunRequest:
    """A session request with a fixed run id."""
    return RunRequest.session(
        setup, subject, task, run_id=kw.pop("run_id", RUN_ID), **kw
    )


def resolution_of(
    config: LoadedConfig, setup: str, subject: str, task: str, **kw: Any
) -> Resolution:
    """Resolve with the stand-in package defaults, version and pinned packages."""
    req_kw = {k: kw.pop(k) for k in ("mode", "overrides", "run_id", "sets") if k in kw}
    kw.setdefault("package_defaults", PACKAGE_DEFAULTS[task])
    kw.setdefault("task_version", TASK_VERSIONS[task])
    kw.setdefault("package_versions", PACKAGES)
    resolution = resolve(config, request(setup, subject, task, **req_kw), **kw)
    resolution.provenance.check_covers(resolution.run)
    return resolution


def run_of(
    config: LoadedConfig, setup: str, subject: str, task: str, **kw: Any
) -> ResolvedRun:
    """The resolved run of :func:`resolution_of`."""
    return resolution_of(config, setup, subject, task, **kw).run


def settings_levels(
    run: ResolvedRun, provenance: Provenance
) -> dict[str, tuple[Any, str]]:
    """Settings leaves as ``{pointer: (value, level)}``, without the settings prefix.

    Leaves the resolver made (an empty block for the running task) are left out.
    """
    out = {}
    for pointer, src in provenance.items():
        path = from_pointer(pointer)
        if path[0] != "settings" or src.origin.kind == "resolver":
            continue
        value: Any = run.settings
        for key in path[1:]:
            value = value[key]
        out[to_pointer(path[1:])] = (value, src.level)
    return out


def tree_as_one_fragment() -> dict[str, Any]:
    """The whole example tree as one fragment, as a one-file config would hold it."""
    merged: dict[str, Any] = {"schema_version": 3}
    for section in ("machines", "setups", "tasks", "subjects"):
        for path in sorted((TREE / section).glob("*.yaml")):
            data = load_yaml(path.read_text(encoding="utf-8"), path.name)
            merged.setdefault(section, {}).update(data[section])
    return merged


def one_fragment_config() -> LoadedConfig:
    """The example tree merged from one in-memory fragment."""
    return merge_fragments([("all.yaml", tree_as_one_fragment())], root=TREE)


class RceSettings(BaseModel):
    """Stand-in for the rce backend's group settings."""

    model_config = ConfigDict(extra="forbid")
    config: str | dict[str, Any] | None = None


RCE_CLAIM = SectionClaim(
    "devices.*[type=cameras].groups.*[backend=rce].settings",
    RceSettings,
    file_fields=("config",),
    owner="msw-rce",
    version="0.0.0",
)
"""The rce backend's claim, as if its package were installed."""


def installed_claims() -> ClaimSet:
    """What discovery returns in these tests: the rce backend only."""
    return ClaimSet.build([RCE_CLAIM])


@pytest.fixture(autouse=True)
def installed_rce_claim(monkeypatch: pytest.MonkeyPatch) -> None:
    """Import into a test module: its loads see the rce claim as installed."""
    import murineshiftwork.config.claims as claims_mod

    monkeypatch.setattr(claims_mod, "discover_config_sections", installed_claims)
