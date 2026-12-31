"""Config files must be UTF-8; anything else is a ConfigError naming the file."""

from __future__ import annotations

import pytest

from murineshiftwork.config.errors import ConfigError
from murineshiftwork.config.host import load_host_file
from murineshiftwork.config.loader import load_config
from murineshiftwork.config.strict_yaml import read_config_text

TEXT = "schema_version: 3\nsetups: {}\n"


def test_utf8_with_or_without_a_bom_reads(tmp_path) -> None:
    for data in (TEXT.encode(), b"\xef\xbb\xbf" + TEXT.encode()):
        (tmp_path / "f.yaml").write_bytes(data)
        assert read_config_text(tmp_path / "f.yaml") == TEXT


@pytest.mark.parametrize("codec", ["utf-16", "utf-16-le"])
def test_a_utf16_extra_file_is_refused_by_name(tmp_path, codec) -> None:
    (tmp_path / "setups").mkdir()
    extra = tmp_path / "rig.yaml"
    extra.write_bytes(TEXT.encode(codec))
    with pytest.raises(ConfigError, match=r"rig\.yaml: not UTF-8.*UTF-16"):
        load_config(tmp_path, extra_files=[extra])


def test_a_cp1252_file_is_refused_by_name(tmp_path) -> None:
    path = tmp_path / "host.yaml"
    path.write_bytes("schema_version: 3\nnote: 5 µl\n".encode("cp1252"))
    with pytest.raises(ConfigError, match=r"host\.yaml: not UTF-8 \(byte \d+\); save"):
        load_host_file(path)
