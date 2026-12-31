"""Layered config: a device's file reference is relative to the file that names it,
for tree files and the run's ``-f`` files alike."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from config_v3_support import installed_rce_claim  # noqa: F401 - autouse fixture

from murineshiftwork.config import RunRequest, UnresolvedReferenceError
from murineshiftwork.config.layered import (
    bundle,
    bundle_reference_loader,
    load_bundle,
    load_layered,
    referenced_files,
)
from murineshiftwork.config.layered_resolve import resolve_layered

CAMS = {"cameras": {"face": {"serial": "CAM-0001", "fps": 30}}}


def machine(reference: str) -> dict[str, Any]:
    return {
        "machines": {
            "rig-a": {
                "namespace": "msw",
                "devices": {
                    "bpod-1": {"type": "bpod", "port": "COM1"},
                    "cams-1": {
                        "type": "cameras",
                        "groups": [
                            {
                                "name": "rce",
                                "backend": "rce",
                                "settings": {"config": reference},
                            }
                        ],
                    },
                },
            }
        }
    }


SETUP = {
    "setups": {
        "setup-x": {"machine": "rig-a", "uses": {"bpod": "bpod-1", "cameras": "cams-1"}}
    }
}


def write(path: Path, body: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump({"schema_version": 3, **body}, sort_keys=False),
        encoding="utf-8",
    )
    return path


def plain(path: Path, body: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(body, sort_keys=False), encoding="utf-8")
    return path


def camera_file(run: Any) -> dict[str, Any]:
    group = run.devices["cams-1"]["groups"][0]
    return dict(group["settings"]["config"])


def check_run(config: Any) -> Any:
    return resolve_layered(config, RunRequest.check_run("setup-x")).run


def test_tree_reference_is_relative_to_its_file(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    write(root / "machines" / "rig-a.yaml", machine("../device_configs/cams.yaml"))
    write(root / "setups" / "setup-x.yaml", SETUP)
    plain(root / "device_configs" / "cams.yaml", CAMS)
    config = load_layered(root)
    inlined = camera_file(check_run(config))
    # recorded relative to the root, as a one-file config would name it
    assert inlined["file"] == "device_configs/cams.yaml"
    assert inlined["content"] == CAMS
    assert referenced_files(config) == ["device_configs/cams.yaml"]


def test_tree_reference_beside_the_root_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    write(root / "machines" / "rig-a.yaml", machine("../../outside.yaml"))
    write(root / "setups" / "setup-x.yaml", SETUP)
    plain(tmp_path / "outside.yaml", CAMS)
    with pytest.raises(UnresolvedReferenceError, match="outside the config root"):
        check_run(load_layered(root))


def test_tree_reference_from_a_machine_file_is_not_read_from_the_root(
    tmp_path: Path,
) -> None:
    root = tmp_path / "tree"
    write(root / "machines" / "rig-a.yaml", machine("device_configs/cams.yaml"))
    write(root / "setups" / "setup-x.yaml", SETUP)
    plain(root / "device_configs" / "cams.yaml", CAMS)
    with pytest.raises(UnresolvedReferenceError) as err:
        check_run(load_layered(root))
    message = str(err.value)
    assert str(root / "machines" / "device_configs" / "cams.yaml") in message
    assert "named in machines/rig-a.yaml" in message


def test_file_reference_is_read_beside_the_file(tmp_path: Path) -> None:
    files = tmp_path / "files"
    rig = write(files / "rig.yaml", {**machine("cams/cams.yaml"), **SETUP})
    plain(files / "cams" / "cams.yaml", CAMS)
    config = load_layered(None, [rig])
    inlined = camera_file(check_run(config))
    assert inlined["content"] == CAMS
    assert inlined["file"] == str((files / "cams" / "cams.yaml").absolute())


def test_file_reference_may_not_leave_its_folder(tmp_path: Path) -> None:
    rig = write(tmp_path / "run" / "rig.yaml", {**machine("../shared/c.yaml"), **SETUP})
    plain(tmp_path / "shared" / "c.yaml", CAMS)
    with pytest.raises(UnresolvedReferenceError, match="outside that file's folder"):
        check_run(load_layered(None, [rig]))


def test_file_reference_may_climb_within_its_folder(tmp_path: Path) -> None:
    rig = write(tmp_path / "run" / "rig.yaml", {**machine("a/../cams.yaml"), **SETUP})
    plain(tmp_path / "run" / "cams.yaml", CAMS)
    assert camera_file(check_run(load_layered(None, [rig])))["content"] == CAMS


def test_file_reference_through_a_symlink_out_of_its_folder_is_refused(
    tmp_path: Path,
) -> None:
    plain(tmp_path / "shared" / "c.yaml", CAMS)
    rig = write(tmp_path / "run" / "rig.yaml", {**machine("link/c.yaml"), **SETUP})
    try:
        (tmp_path / "run" / "link").symlink_to(tmp_path / "shared")
    except OSError:
        pytest.skip("symlinks not permitted here")
    with pytest.raises(UnresolvedReferenceError, match="outside that file's folder"):
        check_run(load_layered(None, [rig]))


def test_file_reference_into_the_secrets_dir_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "run"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "run"))
    monkeypatch.setenv("MSW_MACHINE_CONFIG", str(tmp_path / "absent.yaml"))
    plain(tmp_path / "run" / ".msw-secrets" / "cams.yaml", CAMS)
    rig = write(
        tmp_path / "run" / "rig.yaml", {**machine(".msw-secrets/cams.yaml"), **SETUP}
    )
    with pytest.raises(UnresolvedReferenceError, match="secrets directory"):
        check_run(load_layered(None, [rig]))


def test_file_reference_into_the_host_secrets_path_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = tmp_path / "host.yaml"
    host.write_text(
        f"schema_version: 3\npaths: {{secrets: {tmp_path / 'run' / 'keys'}}}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("MSW_MACHINE_CONFIG", str(host))
    plain(tmp_path / "run" / "keys" / "cams.yaml", CAMS)
    rig = write(tmp_path / "run" / "rig.yaml", {**machine("keys/cams.yaml"), **SETUP})
    with pytest.raises(UnresolvedReferenceError, match="secrets directory"):
        check_run(load_layered(None, [rig]))


def test_referenced_device_file_must_be_a_mapping(tmp_path: Path) -> None:
    rig = write(tmp_path / "run" / "rig.yaml", {**machine("token"), **SETUP})
    (tmp_path / "run" / "token").write_text("not-a-mapping\n", encoding="utf-8")
    with pytest.raises(UnresolvedReferenceError, match="expected a mapping"):
        check_run(load_layered(None, [rig]))


def test_missing_file_reference_names_where_it_looked(tmp_path: Path) -> None:
    other = tmp_path / "other"
    plain(other / "cams.yaml", CAMS)  # not where the reference points
    rig = write(tmp_path / "files" / "rig.yaml", {**machine("cams.yaml"), **SETUP})
    # the first -f file's folder is not a reference root
    with pytest.raises(UnresolvedReferenceError) as err:
        check_run(load_layered(None, [rig], reference_root=other))
    message = str(err.value)
    assert str(tmp_path / "files" / "cams.yaml") in message
    assert "named in cli:-f[0]:rig.yaml" in message


def test_overlay_reference_is_relative_to_the_overlay(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    write(root / "machines" / "rig-a.yaml", machine("../device_configs/cams.yaml"))
    write(root / "setups" / "setup-x.yaml", SETUP)
    plain(root / "device_configs" / "cams.yaml", CAMS)
    other = {"cameras": {"body": {"serial": "CAM-0002", "fps": 60}}}
    plain(tmp_path / "files" / "mine.yaml", other)
    overlay = write(
        tmp_path / "files" / "overlay.yaml",
        {
            "machines": {
                "rig-a": {
                    "devices": {
                        "cams-1": machine("mine.yaml")["machines"]["rig-a"]["devices"][
                            "cams-1"
                        ]
                    }
                }
            }
        },
    )
    inlined = camera_file(check_run(load_layered(root, [overlay])))
    assert inlined["content"] == other


def test_a_bundled_tree_file_keeps_its_relative_reference(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    write(root / "machines" / "rig-a.yaml", machine("../device_configs/cams.yaml"))
    write(root / "setups" / "setup-x.yaml", SETUP)
    plain(root / "device_configs" / "cams.yaml", CAMS)
    config = load_layered(root)
    text = bundle(root, references=referenced_files(config))
    bundled = load_bundle(text)
    run = resolve_layered(
        bundled,
        RunRequest.check_run("setup-x"),
        load_reference=bundle_reference_loader(bundled.references or {}),
    ).run
    assert camera_file(run) == camera_file(check_run(config))
