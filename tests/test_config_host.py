"""The schema 3 host file model."""

from __future__ import annotations

import pytest

from murineshiftwork.config import SchemaVersionError
from murineshiftwork.config.host import (
    HostFile,
    HostFileError,
    load_host_file,
    parse_host_file,
)

MIGRATED = """\
# Host file of machine machine-a: copy to ~/.msw-machine.yaml on that host.
---
schema_version: 3
machine: machine-a
paths:
  bonsai_exe: C:\\\\Bonsai\\\\Bonsai.exe
  secrets: /home/rig/.msw-secrets
services:
  openephys: {url: oe-host}
secrets:
  rce_api_token: {file: "${paths.secrets}/rce_api_token"}
  labwatch_token: {env: LABWATCH_TOKEN}
policy: {package_mismatch: warn}
"""


def test_migrated_shape_loads(tmp_path):
    path = tmp_path / "host.yaml"
    path.write_text(MIGRATED)
    host = load_host_file(path)
    assert host.machine == "machine-a"
    assert host.services["openephys"] == {"url": "oe-host"}
    assert host.secrets["labwatch_token"].env == "LABWATCH_TOKEN"
    assert host.policy.package_mismatch == "warn"


def test_default_policy_refuses():
    host = parse_host_file({"schema_version": 3, "machine": "m"})
    assert host.policy.package_mismatch == "refuse"
    assert isinstance(host, HostFile)


@pytest.mark.parametrize("key", ["settings", "devices", "setups", "subjects"])
def test_config_sections_are_refused(key):
    with pytest.raises(HostFileError, match="belong to the config"):
        parse_host_file({"schema_version": 3, "machine": "m", key: {}})


@pytest.mark.parametrize(
    "bad",
    [
        {"secrets": {"t": {"file": "a", "env": "B"}}},
        {"secrets": {"t": {}}},
        {"policy": {"package_mismatch": "ignore"}},
        {"paths": {"data": 5}},
        {"token": "abc"},
    ],
)
def test_bad_content_is_refused(bad):
    with pytest.raises(HostFileError):
        parse_host_file({"schema_version": 3, "machine": "m", **bad})


@pytest.mark.parametrize(
    "data", [{"machine": "m"}, {"schema_version": 2, "machine": "m"}]
)
def test_other_versions_are_refused(data):
    with pytest.raises(SchemaVersionError):
        parse_host_file(data)


def test_lookup_needs_a_schema_3_file(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("MSW_MACHINE_CONFIG", raising=False)
    with pytest.raises(HostFileError, match="no schema 3 host file"):
        load_host_file()
    legacy = tmp_path / ".murineshiftwork" / "msw_machine.yaml"
    legacy.parent.mkdir()
    legacy.write_text("machine_name: m\n")
    with pytest.warns(FutureWarning), pytest.raises(HostFileError):
        load_host_file()
    monkeypatch.setenv("MSW_MACHINE_CONFIG", str(tmp_path / "h.yaml"))
    (tmp_path / "h.yaml").write_text(MIGRATED)
    assert load_host_file().machine == "machine-a"
