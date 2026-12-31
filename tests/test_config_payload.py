"""The resolved run payload: immutable, versioned, tolerant, hashed over RFC 8785 JCS."""

from __future__ import annotations

import copy
import json
import pickle
import shutil

import pytest
import yaml
from config_v3_support import (
    PS,
    RUN_ID,
    S1,
    S2,
    TREE,
    installed_rce_claim,  # noqa: F401 - autouse fixture
    one_fragment_config,
    request,
    resolution_of,
    run_of,
    tree_as_one_fragment,
)
from pydantic import ValidationError

from murineshiftwork.config import (
    HASH_SCOPE,
    PAYLOAD_VERSION,
    ConfigError,
    ContentHashError,
    PayloadVersionError,
    ResolvedRun,
    RunRequest,
    RunSource,
    SchemaVersionError,
    Translation,
    canonical_json,
    defaults_sha256,
    load_config,
    resolve,
    sha256_hex,
)
from murineshiftwork.config.run import hash_view


@pytest.fixture
def config():
    return load_config(TREE, source=RunSource(revision="rev-1"))


@pytest.fixture
def run(config):
    return run_of(config, "setup-a", S1, "task_a")


# --- frozen and unshared -----------------------------------------------------


def test_run_is_frozen(run):
    with pytest.raises(ValidationError):
        run.mode = "x"
    with pytest.raises(TypeError, match="read-only"):
        run.settings["barcode"] = {}
    with pytest.raises(TypeError, match="read-only"):
        run.boxes["box-a"]["valves"].clear()
    with pytest.raises(TypeError, match="read-only"):
        run.devices["bpod-a"].update(port="COM9")
    with pytest.raises(TypeError, match="read-only"):
        run.settings["tasks"]["task_a"]["curriculum"]["enabled"] = 1
    assert isinstance(run.settings["sound"]["reward"], dict)
    run.verify()


def test_run_shares_nothing_with_the_config(config):
    run = run_of(config, "setup-a", S1, "task_a")
    before = run.compute_hash()
    box = config.document.machines["machine-a"].boxes["box-a"]
    box.valves[2].calibration.points.clear()  # type: ignore[union-attr]
    config.document.subjects[S1].settings["sound"]["reward"]["amplitude"] = 0.9
    config.document.subjects[S1].identity.aliases.append("x")
    assert run.compute_hash() == before
    assert run.boxes["box-a"]["valves"]["2"]["calibration"]["points"]
    assert run.settings["sound"]["reward"]["amplitude"] == 0.1
    assert run.identity["aliases"] == ()
    run.verify()


def test_run_survives_copy_and_pickle(run):
    assert copy.deepcopy(run) == run
    assert pickle.loads(pickle.dumps(run)) == run


def test_json_and_yaml_round_trip(config):
    run = run_of(config, "setup-c", S2, PS, mode="probe")
    assert ResolvedRun.from_json(run.to_json()) == run
    as_yaml = yaml.safe_dump(run.model_dump(mode="json"))
    assert ResolvedRun.model_validate(yaml.safe_load(as_yaml)) == run


# --- payload version and tolerance -----------------------------------------------


def test_payload_records_version_and_features(run):
    data = json.loads(run.to_json())
    assert data["model"] == "msw.resolved_run"
    assert data["schema_version"] == PAYLOAD_VERSION == "1.5"
    assert data["config_schema_version"] == 3
    assert data["features"] == []


def test_same_major_payload_with_unknown_keys_loads_and_keeps_them(run):
    data = json.loads(run.to_json())
    data["schema_version"] = "1.7"
    data["dispatched_by"] = {"server": "s1"}
    data["machine"]["agent"] = {"port": 1}
    run2 = ResolvedRun.from_json(json.dumps(data))
    assert run2.model_extra == {"dispatched_by": {"server": "s1"}}
    assert run2.machine.model_extra == {"agent": {"port": 1}}
    with pytest.raises(TypeError, match="read-only"):
        run2.model_extra["dispatched_by"]["server"] = "x"  # type: ignore[index]
    assert json.loads(run2.to_json())["dispatched_by"] == {"server": "s1"}


def test_unknown_hashed_keys_from_a_newer_writer_verify_over_the_raw_json(run):
    data = json.loads(run.to_json())
    data["schema_version"] = "1.3"
    data["settings"]["new_key"] = 1
    data["payload_sha256"] = "0" * 64
    with pytest.raises(ContentHashError):
        ResolvedRun.from_json(json.dumps(data))
    from murineshiftwork.config import sha256_hex

    data["payload_sha256"] = sha256_hex(hash_view(data))
    assert ResolvedRun.from_json(json.dumps(data)).settings["new_key"] == 1


@pytest.mark.parametrize("version", ["2.0", "0.9", "1", "1.0.0", 1.0, None])
def test_payload_of_another_major_version_is_refused(run, version):
    data = json.loads(run.to_json())
    data["schema_version"] = version
    with pytest.raises(PayloadVersionError):
        ResolvedRun.from_json(json.dumps(data))


def test_payload_of_another_model_is_refused(run):
    data = json.loads(run.to_json())
    data["model"] = "msw.session"
    with pytest.raises(PayloadVersionError, match="model"):
        ResolvedRun.from_json(json.dumps(data))


def test_resolved_run_is_registered(run):
    from murineshiftwork.components import REGISTRY, RegistryError

    assert REGISTRY.lookup("msw.resolved_run", "1.5") is ResolvedRun
    loaded = REGISTRY.load(json.loads(run.to_json()))
    assert loaded == run
    assert issubclass(SchemaVersionError, RegistryError)


def test_state_revision_tracks_the_subject_state(config, run):
    assert run.state_revision and len(run.state_revision) == 64
    doc = config.document.model_copy(deep=True)
    doc.subjects[S1].state.tasks["other"] = {"level": 1}
    from config_v3_support import PACKAGE_DEFAULTS, PACKAGES

    other = resolve(
        doc,
        request("setup-a", S1, "task_a"),
        package_defaults=PACKAGE_DEFAULTS["task_a"],
        task_version=3,
        package_versions=PACKAGES,
    ).run
    assert other.state_revision != run.state_revision
    assert other.payload_sha256 == run.payload_sha256


def test_payload_needing_an_unknown_feature_is_refused(run):
    data = json.loads(run.to_json())
    data["features"] = ["reward_cap"]
    with pytest.raises(PayloadVersionError, match="reward_cap"):
        ResolvedRun.from_json(json.dumps(data))


@pytest.mark.parametrize("schema", [2, 3.0, "3", True])
def test_payload_of_another_schema_version_is_refused(run, schema):
    data = json.loads(run.to_json())
    data["config_schema_version"] = schema
    with pytest.raises(SchemaVersionError):
        ResolvedRun.from_json(json.dumps(data))


@pytest.mark.parametrize(
    "text",
    ['{"a": 1, "a": 2}', '{"x": NaN}', "[1]", '{"x": Infinity}'],
)
def test_payload_json_is_parsed_strictly(text):
    with pytest.raises(ConfigError):
        ResolvedRun.from_json(text)


# --- Task.version -----------------------------------------------------------------


def test_task_version_is_carried_into_the_payload(config):
    run = run_of(config, "setup-a", S1, "task_a", task_version=7)
    assert run.task.version == 7
    assert json.loads(run.to_json())["task"] == {"name": "task_a", "version": 7}


def test_task_version_from_the_document(config):
    doc = config.document.model_copy(deep=True)
    doc.tasks["task_a"].version = 4
    run = resolve(doc, request("setup-a", S1, "task_a")).run
    assert run.task.version == 4


def test_task_version_is_never_invented(config):
    run = resolve(config, request("setup-a", S1, "task_a")).run
    assert run.task.version is None


def test_task_version_conflict_is_refused(config):
    doc = config.document.model_copy(deep=True)
    doc.tasks["task_a"].version = 4
    with pytest.raises(ConfigError, match="version 4.*package 3"):
        resolve(doc, request("setup-a", S1, "task_a"), task_version=3)


# --- hash: RFC 8785 and scope ---------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (3.0, "3"),
        (-0.0, "0"),
        (1e21, "1e+21"),
        (1e-7, "1e-7"),
        (0.000001, "0.000001"),
        (333333333.33333329, "333333333.3333333"),
        ({"b": 1, "a": [True, None]}, '{"a":[true,null],"b":1}'),
        (
            {"\u20ac": 1, "\U0001f600": 2, "\r": 3},
            '{"\\r":3,"\u20ac":1,"\U0001f600":2}',
        ),
        ("\u2028\x1f", '"\u2028\\u001f"'),
    ],
)
def test_canonical_json_follows_rfc_8785(value, text):
    assert canonical_json(value) == text


@pytest.mark.parametrize("value", [float("nan"), 2**60, {1: 2}, b"x"])
def test_canonical_json_refuses_values_without_a_form(value):
    with pytest.raises(ConfigError):
        canonical_json(value)


def test_hash_ignores_number_spelling(config):
    # a float key: 1 and 1.0 are the same number (an integer key refuses 3.0)
    a = run_of(config, "setup-a", S1, "task_a", overrides={"barcode": {"tolerance": 1}})
    b = run_of(
        config, "setup-a", S1, "task_a", overrides={"barcode": {"tolerance": 1.0}}
    )
    assert a.payload_sha256 == b.payload_sha256


def test_hash_is_the_same_for_one_file_and_split_layouts(tmp_path):
    split = tmp_path / "split"
    shutil.copytree(TREE, split)
    one = tmp_path / "one"
    (one / "setups").mkdir(parents=True)
    shutil.copytree(TREE / "device_configs", one / "device_configs")
    (one / "setups" / "everything.yaml").write_text(
        yaml.safe_dump(tree_as_one_fragment()), encoding="utf-8"
    )
    a, a_prov = resolution_of(load_config(split), "setup-c", S2, PS, mode="habituation")
    b, b_prov = resolution_of(load_config(one), "setup-c", S2, PS, mode="habituation")
    assert a_prov != b_prov
    assert a_prov.keys() == b_prov.keys()
    assert a.model_dump(exclude={"provenance"}) == b.model_dump(exclude={"provenance"})
    c = run_of(one_fragment_config(), "setup-c", S2, PS, mode="habituation")
    assert c.payload_sha256 == a.payload_sha256


def test_hash_leaves_out_run_identity_source_and_host_facts(config, tmp_path):
    base = run_of(config, "setup-a", S1, "task_a")
    shutil.copytree(TREE, tmp_path / "cfg")
    machine = tmp_path / "cfg" / "machines" / "machine-a.yaml"
    text = machine.read_text(encoding="utf-8")
    text = text.replace('data_dir: "D:/data"', 'data_dir: "E:/elsewhere"')
    text = text.replace("os: windows", "os: windows-11")
    machine.write_text(text, encoding="utf-8")
    other_cfg = load_config(tmp_path / "cfg", source=RunSource(kind="git", id="x"))
    other = run_of(
        other_cfg,
        "setup-a",
        S1,
        "task_a",
        run_id="00000000-0000-4000-8000-000000000002",
        resolved_by="server-a",
    )
    assert other.machine.paths["data_dir"] == "E:/elsewhere"
    assert other.run_id != base.run_id
    assert other.payload_sha256 == base.payload_sha256


@pytest.mark.parametrize(
    "change",
    [
        {"overrides": {"barcode": {"bits": 21}}},
        {"task_version": 4},
        {"package_versions": {"msw-io": "0.0.1"}},
        {"package_defaults": {"barcode": {"bits": 20}}},
        {"mode": "mode_x"},
    ],
)
def test_hash_follows_what_runs(config, run, change):
    other = run_of(config, "setup-a", S1, "task_a", **change)
    assert other.payload_sha256 != run.payload_sha256


def test_tampered_payload_is_refused(run):
    tampered = json.loads(run.to_json())
    tampered["settings"]["barcode"]["bits"] = 21
    with pytest.raises(ContentHashError):
        ResolvedRun.from_json(json.dumps(tampered))
    assert ResolvedRun.from_json(json.dumps(tampered), verify=False).settings


def test_defaults_hash_is_recorded(run):
    from config_v3_support import PACKAGE_DEFAULTS

    assert run.defaults_sha256 == defaults_sha256(PACKAGE_DEFAULTS["task_a"])
    assert set(HASH_SCOPE) >= {"settings", "task", "packages", "defaults_sha256"}


# --- RunRequest ------------------------------------------------------------------


def test_run_request_shape():
    req = RunRequest.session("setup-a", S1, "task_a")
    assert req.kind == "session"
    assert len(req.run_id) == 36
    upper = RunRequest(
        kind="check", run_id=RUN_ID.upper(), setup="setup-a", parent_run_id=RUN_ID
    )
    assert upper.run_id == RUN_ID
    with pytest.raises(ValidationError, match="not a UUID"):
        RunRequest(kind="session", run_id="run-1", setup="a", subject=S1, task="t")
    with pytest.raises(ValidationError, match="needs a subject and a task"):
        RunRequest(kind="session", run_id=RUN_ID, setup="a", task="t")
    with pytest.raises(ValidationError):
        RunRequest(kind="calibrate", run_id=RUN_ID, setup="a")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        RunRequest(kind="check", run_id=RUN_ID, setup="a", subjects=[S1])  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        req.setup = "setup-b"


def test_run_id_and_placeholders_are_carried_outside_the_hash(config, run):
    req = RunRequest(
        kind="session",
        run_id="00000000-0000-4000-8000-0000000000aa",
        setup="setup-a",
        subject=S1,
        task="task_a",
        container={"id": "host-session-1", "role": "behaviour"},
        parent_run_id=RUN_ID,
        group={"id": "g1", "index": 0, "size": 1},
    )
    from config_v3_support import PACKAGE_DEFAULTS, PACKAGES

    other = resolve(
        config,
        req,
        package_defaults=PACKAGE_DEFAULTS["task_a"],
        task_version=3,
        package_versions=PACKAGES,
    ).run
    assert other.run_id == req.run_id
    assert other.container is not None and other.container.id == "host-session-1"
    assert other.parent_run_id == RUN_ID
    assert other.group is not None and other.group.size == 1
    assert other.payload_sha256 == run.payload_sha256


# --- secrets by name only -------------------------------------------------------------


def test_secrets_appear_by_name_only(config, tmp_path):
    override = tmp_path / "hook.yaml"
    override.write_text(
        "schema_version: 3\nsetups:\n  setup-c:\n    settings:\n      hooks:\n"
        "        notify: {phase: post_task, token: {secret: notify_token}}\n",
        encoding="utf-8",
    )
    loaded = load_config(TREE, [override])
    run = run_of(loaded, "setup-c", S2, PS)
    assert run.secrets_required == ("notify_token",)
    assert run.settings["hooks"]["notify"]["token"] == {"secret": "notify_token"}


# --- translation: the alias table is in the hash, the map is recorded -----------

ALIASES = {
    "alias_version": 1,
    "keys": {"bit_ms": "barcode.bit", "init_ms": "barcode.init"},
}
SWAPPED = {
    "alias_version": 1,
    "keys": {"bit_ms": "barcode.init", "init_ms": "barcode.bit"},
}


def _translated(run, aliases, map_data=None):
    t = Translation.of(aliases, map_data)
    return run.model_copy(
        update={"aliases_sha256": t.aliases_sha256, "map_sha256": t.map_sha256}
    ).with_hash()


def test_a_swapped_alias_target_changes_the_hash(run):
    assert _translated(run, ALIASES).payload_sha256 != (
        _translated(run, SWAPPED).payload_sha256
    )


def test_the_map_is_recorded_outside_the_hash(run):
    a = _translated(run, ALIASES, {"excluded": {"setups": []}})
    b = _translated(run, ALIASES, {"excluded": {"setups": ["setup-a"]}})
    c = _translated(run, ALIASES)
    assert a.map_sha256 != b.map_sha256
    assert c.map_sha256 is None
    assert a.payload_sha256 == b.payload_sha256 == c.payload_sha256


def test_the_alias_hash_is_of_the_content(run):
    assert Translation.of({1: "a"}) == Translation.of({"1": "a"})
    a = _translated(run, ALIASES, {"m": 1})
    data = json.loads(a.to_json())
    assert data["aliases_sha256"] == sha256_hex(ALIASES)
    assert data["map_sha256"] == sha256_hex({"m": 1})
    assert ResolvedRun.from_json(a.to_json()) == a


def test_a_run_without_an_alias_table_hashes_as_before(run):
    data = json.loads(run.to_json())
    assert data["aliases_sha256"] is None
    data.pop("aliases_sha256")
    data.pop("map_sha256")
    assert sha256_hex(hash_view(data)) == run.payload_sha256


def test_resolve_layered_records_the_translation(tmp_path):
    from test_config_layered import TREE as LAYERED
    from test_config_layered import resolved, write

    from murineshiftwork.config.layered import load_layered

    config = load_layered(write(tmp_path / "tree", LAYERED))
    plain = resolved(config).run
    swapped = resolved(config, translation=Translation.of(SWAPPED)).run
    kept = resolved(config, translation=Translation.of(ALIASES, {"m": 1})).run
    assert kept.aliases_sha256 == sha256_hex(ALIASES)
    assert kept.map_sha256 == sha256_hex({"m": 1})
    assert len({plain.payload_sha256, swapped.payload_sha256, kept.payload_sha256}) == 3
    kept.verify()
