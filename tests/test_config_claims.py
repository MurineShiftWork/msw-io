"""Claims on the config tree: device models, plugin sections, file fields."""

from __future__ import annotations

import pytest
from config_v3_support import (
    PS,
    RCE_CLAIM,
    S2,
    TREE,
    RceSettings,
    installed_rce_claim,  # noqa: F401 - autouse fixture
    request,
    run_of,
)
from msw_plugin_api.sections import ClaimSet, ConfigSectionProblem, SectionClaim
from pydantic import BaseModel, ConfigDict

from murineshiftwork.config import ConfigError, ConfigValidationError, load_config
from murineshiftwork.config.claims import claim_set, core_claims
from murineshiftwork.config.loader import merge_fragments


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OpenEphys(_Strict):
    rate_hz: int


class Weigh(_Strict):
    target_g: float


def _machine(**machine):
    return {"schema_version": 3, "machines": {"m": machine}}


def _cams(*groups):
    return _machine(devices={"cams": {"type": "cameras", "groups": list(groups)}})


RCE_GROUP = {"name": "eye", "backend": "rce", "settings": {"config": "c.yaml"}}


# --- device models ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("device", "match"),
    [
        ({"type": "bpod", "serial": "x"}, r"devices\.d\.bpod\.serial"),
        ({"type": "stage_tower", "axes": {"x": {"id": 1, "speed": 2}}}, "speed"),
        ({"type": "cameras", "backend": "rce"}, r"cameras\.backend"),
        ({"type": "cameras", "config": "c.yaml"}, r"cameras\.config"),
    ],
)
def test_device_fields_are_closed_per_type(device, match):
    with pytest.raises(ConfigValidationError, match=match):
        merge_fragments([("f", _machine(devices={"d": device}))])


def test_camera_names_are_unique_across_groups():
    flir = {"name": "top", "backend": "flir_bonsai", "units": [{"name": "a"}]}
    rce = {"name": "eye", "backend": "rce", "units": [{"name": "a"}]}
    with pytest.raises(
        ConfigValidationError, match=r"camera names used twice: \['a'\]"
    ):
        merge_fragments([("f", _cams(flir, rce))])


# --- sections at extension points --------------------------------------------------


def test_claimant_validates_its_group_settings():
    claims = ClaimSet.build([RCE_CLAIM])
    loaded = merge_fragments([("f", _cams(RCE_GROUP))], claims=claims)
    assert loaded.warnings == []
    bad = {**RCE_GROUP, "settings": {"confg": "c.yaml"}}
    with pytest.raises(
        ConfigValidationError, match=r"msw-rce 0\.0\.0: confg: Extra inputs.*\(in f\)"
    ):
        merge_fragments([("f", _cams(bad))], claims=claims)


def test_unclaimed_section_is_a_warning_not_validated():
    group = {"name": "top", "backend": "flir_bonsai", "settings": {"anything": 1}}
    loaded = merge_fragments(
        [("f", _cams(group, RCE_GROUP))], claims=ClaimSet.build([RCE_CLAIM])
    )
    [warning] = loaded.warnings
    assert warning.where == "machines.m.devices.cams.groups.0.settings"
    assert "not validated" in warning.message


def test_conflict_on_a_used_path_names_both_claimants():
    other = SectionClaim(
        "devices.*.groups.*.settings", RceSettings, owner="other-cams", version="1.0"
    )
    claims = ClaimSet.build([RCE_CLAIM, other])
    with pytest.raises(ConfigValidationError, match="msw-rce 0.0.0.*other-cams 1.0"):
        merge_fragments([("f", _cams(RCE_GROUP))], claims=claims)
    # not used by this tree: no error
    merge_fragments([("f", _machine())], claims=claims)


def test_plugin_claiming_a_core_field_conflicts_with_core():
    grab = SectionClaim("devices.*.groups.*.units", RceSettings, owner="grabby")
    plugin_and_core = claim_set(ClaimSet.build([grab]))
    assert any("core" in c.message for c in plugin_and_core.conflicts)


def test_services_are_validated_by_their_claimant():
    claims = ClaimSet.build([SectionClaim("services.openephys", OpenEphys, owner="oe")])
    merge_fragments(
        [("f", _machine(services={"openephys": {"rate_hz": 1}}))], claims=claims
    )
    with pytest.raises(ConfigValidationError, match="services.openephys: oe"):
        merge_fragments([("f", _machine(services={"openephys": {}}))], claims=claims)


def test_unusable_entry_points_are_warnings():
    problem = ConfigSectionProblem("bad", "pkg:CLAIMS", "ImportError: gone")
    loaded = merge_fragments([("f", _machine())], claims=ClaimSet((), (), (problem,)))
    assert [str(w) for w in loaded.warnings] == [
        "entry point bad: pkg:CLAIMS: ImportError: gone"
    ]


def test_core_claims_cover_the_typed_settings_sections():
    paths = {c.path for c in core_claims()}
    assert {"settings.barcode", "settings.cameras", "settings.sound"} <= paths
    assert all(c.owner == "core" for c in core_claims())


# --- at resolve ---------------------------------------------------------------------


def test_file_field_is_inlined_only_with_the_claimant_installed():
    config = load_config(TREE)
    group = run_of(config, "setup-c", S2, PS).devices["cams-1"]["groups"][0]
    assert group["settings"]["config"]["file"].endswith("setup-c.cameras.yaml")
    bare = load_config(TREE, claims=ClaimSet())
    group = run_of(bare, "setup-c", S2, PS).devices["cams-1"]["groups"][0]
    assert group["settings"]["config"] == "device_configs/cameras/setup-c.cameras.yaml"
    assert any("cams-1.groups.0.settings" in w.where for w in bare.warnings)


def test_merged_hook_block_is_checked_without_core_keys(tmp_path):
    from murineshiftwork.config import resolve

    weigh = SectionClaim("settings.hooks.weigh_subject", Weigh, owner="scale-hook")
    claims = ClaimSet.build([RCE_CLAIM, weigh])
    config = load_config(TREE, claims=claims)
    with pytest.raises(ConfigError, match=r"hooks\.weigh_subject: scale-hook"):
        resolve(config, request("setup-c", S2, PS))
    target = tmp_path / "target.yaml"
    target.write_text(
        "schema_version: 3\nsetups:\n  setup-c:\n    settings:\n"
        "      hooks: {weigh_subject: {target_g: 1.0}}\n",
        encoding="utf-8",
    )
    config = load_config(TREE, [target], claims=claims)
    run = resolve(config, request("setup-c", S2, PS)).run
    assert run.settings["hooks"]["weigh_subject"] == {
        "phase": "post_task",
        "target_g": 1.0,
    }


# --- claimants in the run --------------------------------------------------------------


def test_run_records_the_claimants_it_used():
    from murineshiftwork.config.claims import run_claims_sha256

    config = load_config(TREE)
    with_cams = run_of(config, "setup-c", S2, PS)
    assert with_cams.packages["msw-rce"] == "0.0.0"
    assert with_cams.claims_sha256 == run_claims_sha256([RCE_CLAIM])
    # a run without a camera device uses no plugin claim
    no_cams = run_of(config, "setup-a", "prj001_m0001", "task_a")
    assert "msw-rce" not in no_cams.packages
    assert no_cams.claims_sha256 == run_claims_sha256([])
    assert no_cams.claims_sha256 != with_cams.claims_sha256


def test_claims_hash_changes_with_a_claimant_model():
    class Wider(RceSettings):
        fps: int | None = None

    from murineshiftwork.config.claims import run_claims_sha256

    wider = SectionClaim(
        RCE_CLAIM.path, Wider, file_fields=("config",), owner="msw-rce"
    )
    assert run_claims_sha256([wider]) != run_claims_sha256([RCE_CLAIM])


# --- disabled hooks, groups without settings -------------------------------------------


def test_disabled_hook_needs_no_claim_and_uses_none():
    from murineshiftwork.config.claims import check_settings, used_claims

    settings = {"hooks": {"weigh_subject": {"enabled": False, "phase": "post_task"}}}
    assert check_settings(settings, ClaimSet()) == []
    weigh = SectionClaim("settings.hooks.weigh_subject", Weigh, owner="scale-hook")
    claims = ClaimSet.build([weigh])
    assert check_settings(settings, claims) == []
    assert used_claims(claims, {}, settings) == []
    enabled = {"hooks": {"weigh_subject": {"phase": "post_task"}}}
    assert [c.owner for c in used_claims(claims, {}, enabled)] == ["scale-hook"]
    assert check_settings(enabled, claims)[0].severity == "error"


def test_group_without_settings_is_checked_with_an_empty_block():
    class NeedsFile(_Strict):
        config: str

    strict = SectionClaim(
        "devices.*[type=cameras].groups.*[backend=strict].settings",
        NeedsFile,
        owner="msw-strict",
        version="1.0",
    )
    claims = ClaimSet.build([strict])
    with pytest.raises(ConfigValidationError, match="groups.0.settings: msw-strict"):
        merge_fragments(
            [("f", _cams({"name": "eye", "backend": "strict"}))], claims=claims
        )
    # a group of a backend nobody claims stays silent without settings
    loaded = merge_fragments(
        [("f", _cams({"name": "eye", "backend": "other"}))], claims=claims
    )
    assert loaded.warnings == []


def test_group_without_settings_records_its_backends_distribution():
    from murineshiftwork.config.claims import used_claims

    claims = ClaimSet.build([RCE_CLAIM])
    machine = _cams({"name": "eye", "backend": "rce"})["machines"]["m"]
    assert [c.owner for c in used_claims(claims, machine, {})] == ["msw-rce"]


def test_camera_failure_abort_is_refused_at_load():
    for value in ("raise", "continue"):
        merge_fragments(
            [("f", _subject_cameras(value))],
        )
    with pytest.raises(ConfigValidationError, match=r"failure.*'raise' or 'continue'"):
        merge_fragments([("f", _subject_cameras("abort"))])


def _subject_cameras(failure):
    return {
        "schema_version": 3,
        "setups": {
            "s": {"machine": "m", "settings": {"cameras": {"failure": failure}}}
        },
    }
