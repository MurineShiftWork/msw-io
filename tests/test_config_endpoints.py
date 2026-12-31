"""Endpoints and secrets the config may not hold: camera devices, device sections
and the files they reference; the host file's camera agents."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from murineshiftwork.config import ConfigError
from murineshiftwork.config.host import HostFileError, parse_host_file
from murineshiftwork.config.layered import bundle_reference_loader, load_layered
from murineshiftwork.config.models import ConfigDocument
from murineshiftwork.config.resolve import file_reference_loader

TREE: dict[str, Any] = {
    "machines/rig-a.yaml": {
        "machines": {"rig-a": {"devices": {"bpod-1": {"type": "bpod", "port": "COM1"}}}}
    },
}

ENSEMBLE = """\
agents:
  agent-a:
    camera_config:
      description: top
  agent-b:
    api_url: http://agent-b.example.invalid/api/v1
    camera_config:
      description: left
"""


def write(root: Path, rel: str, body: dict[str, Any]) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump({"schema_version": 3, **body}, sort_keys=False),
        encoding="utf-8",
    )
    return path


def cameras(settings: dict[str, Any]) -> dict[str, Any]:
    group = {"name": "rce", "backend": "rce", "settings": settings}
    device = {"type": "cameras", "groups": [group]}
    return {"machines": {"rig-a": {"devices": {"cams-1": device}}}}


def line_of(path: Path, text: str) -> int:
    lines = path.read_text(encoding="utf-8").splitlines()
    return next(i for i, line in enumerate(lines, 1) if text in line)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for rel, body in TREE.items():
        write(tmp_path / "tree", rel, body)
    return tmp_path / "tree"


# --- config files ----------------------------------------------------------------------


def test_a_plain_token_in_a_camera_group_is_refused_with_file_and_line(
    tree: Path, tmp_path: Path
) -> None:
    f = write(tmp_path / "f", "req.yaml", cameras({"config": "c.yaml", "token": "x1"}))
    with pytest.raises(ConfigError) as exc:
        load_layered(tree, [f])
    (line,) = [m for m in str(exc.value).splitlines() if "token" in m]
    # list items have no line of their own: the line of the list key stands for them
    assert f"req.yaml:{line_of(f, 'groups:')}:" in line
    assert "settings.token: a secret written in the config" in line
    assert "x1" not in str(exc.value)


@pytest.mark.parametrize(
    "key", ["api_token", "password", "secret", "key", "db_password"]
)
def test_secret_like_keys_with_a_string_are_refused_in_any_device(
    tree: Path, tmp_path: Path, key: str
) -> None:
    device = {"type": "bpod", "port": "COM2", key: "x1"}
    body = {"machines": {"rig-a": {"devices": {"bpod-2": device}}}}
    f = write(tmp_path / "f", "dev.yaml", body)
    with pytest.raises(ConfigError, match=f"devices.bpod-2.{key}: a secret written"):
        load_layered(tree, [f])


@pytest.mark.parametrize("key", ["token", "api_key", "device", "password"])
def test_a_secret_reference_in_a_device_is_not_a_written_secret(
    tree: Path, tmp_path: Path, key: str
) -> None:
    ref = {"secret": "cam_token"}
    f = write(tmp_path / "f", "ok.yaml", cameras({"config": "c.yaml", key: ref}))
    found = load_layered(tree, [f]).document.machines["rig-a"].devices["cams-1"]
    assert found.groups[0].settings[key] == ref


def test_a_device_schema_still_decides_whether_a_field_takes_a_reference(
    tree: Path, tmp_path: Path
) -> None:
    device = {"type": "sound", "device": {"secret": "card_name"}}
    body = {"machines": {"rig-a": {"devices": {"sound-1": device}}}}
    f = write(tmp_path / "f", "dev.yaml", body)
    with pytest.raises(ConfigError) as exc:
        load_layered(tree, [f])
    assert "a secret written" not in str(exc.value)
    assert "sound-1" in str(exc.value)


@pytest.mark.parametrize(
    "value",
    [
        {"secret": "bpod_token", "other": "x1"},  # not the reference shape
        {"nested": {"token": "x1"}},  # a written secret below a mapping
    ],
)
def test_a_written_secret_beside_or_below_a_mapping_is_refused(
    tree: Path, tmp_path: Path, value: dict[str, Any]
) -> None:
    f = write(tmp_path / "f", "dev.yaml", cameras({"config": "c.yaml", "x": value}))
    with pytest.raises(ConfigError, match="a secret written"):
        load_layered(tree, [f])


def test_a_secret_reference_in_a_referenced_file_is_still_refused() -> None:
    load = bundle_reference_loader({"cams.yaml": "token: {secret: cam_token}\n"})
    with pytest.raises(ConfigError, match="token.secret: a secret written"):
        load("cams.yaml")


@pytest.mark.parametrize("key", ["api_url", "url", "host", "port", "stream_port"])
def test_an_endpoint_in_a_camera_device_is_refused(
    tree: Path, tmp_path: Path, key: str
) -> None:
    f = write(tmp_path / "f", "cam.yaml", cameras({"config": "c.yaml", key: "x"}))
    with pytest.raises(ConfigError) as exc:
        load_layered(tree, [f])
    assert f"cam.yaml:{line_of(f, 'groups:')}:" in str(exc.value)
    assert "endpoints (url, host, port) are host facts" in str(exc.value)


def test_a_serial_port_is_not_an_endpoint(tree: Path) -> None:
    assert load_layered(tree).document.machines["rig-a"].devices["bpod-1"]


def test_the_document_model_refuses_them_too() -> None:
    body = cameras({"config": "c.yaml", "token": "x1"})
    with pytest.raises(ValidationError, match="settings.token: a secret written"):
        ConfigDocument.model_validate(body)


# --- referenced files ------------------------------------------------------------------


def test_an_agent_url_in_a_referenced_file_names_the_host_key(tmp_path: Path) -> None:
    (tmp_path / "cams.yaml").write_text(ENSEMBLE, encoding="utf-8")
    with pytest.raises(ConfigError) as exc:
        file_reference_loader(tmp_path)("cams.yaml")
    assert str(exc.value) == (
        "cams.yaml:6: agents.agent-b.api_url: camera agent endpoints are host "
        "facts; put the URL in the host file at services.camera_agents.agent-b.url"
    )


def test_a_bundled_reference_is_checked_the_same(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cams.yaml:6: agents.agent-b.api_url"):
        bundle_reference_loader({"cams.yaml": ENSEMBLE})("cams.yaml")


@pytest.mark.parametrize(
    ("text", "where"),
    [
        ("api_token: x1\nagents: {}\n", "cams.yaml:1: api_token: a secret written"),
        (
            "agents:\n  agent-a:\n    camera_config:\n      preview_stream:\n"
            "        host: 0.0.0.0\n",
            "cams.yaml:5: agents.agent-a.camera_config.preview_stream.host: endpoints",
        ),
        (
            "agents:\n  agent-a:\n    camera_config:\n      preview_stream:\n"
            "        port: 8001\n",
            "cams.yaml:5: agents.agent-a.camera_config.preview_stream.port: endpoints",
        ),
    ],
)
def test_secrets_hosts_and_ports_in_a_referenced_file_are_refused(
    text: str, where: str
) -> None:
    with pytest.raises(ConfigError, match=where.replace(".", r"\.")):
        bundle_reference_loader({"cams.yaml": text})("cams.yaml")


def test_a_referenced_file_naming_agents_only_loads() -> None:
    text = "agents:\n  agent-a:\n    camera_config: {description: top}\n"
    content = bundle_reference_loader({"cams.yaml": text})("cams.yaml")
    assert list(content["agents"]) == ["agent-a"]


# --- host file -------------------------------------------------------------------------


def host(**services: Any) -> dict[str, Any]:
    return {"schema_version": 3, "machine": "rig-a", "services": services}


def test_the_host_file_holds_camera_agents_and_their_token() -> None:
    agents = {
        "token": {"secret": "camera-agents"},
        "agent-a": {"url": "http://agent-a.example.invalid/api/v1"},
    }
    parsed = parse_host_file(host(camera_agents=agents))
    assert parsed.services["camera_agents"] == agents


@pytest.mark.parametrize(
    ("agents", "message"),
    [
        ({"token": "x1"}, "camera_agents.token: the agents' token is a secret"),
        ({"agent-a": "http://a"}, "camera_agents.agent-a: a camera agent is {url"),
        ({"agent-a": {"url": "u", "token": "x1"}}, "a camera agent is {url"),
        ({"agent-a": {"url": ""}}, "camera_agents.agent-a.url: must be a non-empty"),
    ],
)
def test_a_malformed_camera_agent_block_is_refused(
    agents: dict[str, Any], message: str
) -> None:
    with pytest.raises(HostFileError, match=message.replace("{", r"\{")):
        parse_host_file(host(camera_agents=agents))
