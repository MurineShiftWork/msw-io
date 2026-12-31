"""Session text files are UTF-8 with LF on every OS; old cp1252 files still read."""

from __future__ import annotations

import locale

import pytest

from murineshiftwork.io import _atomic_write_text
from murineshiftwork.io.text import read_text
from murineshiftwork.namespace import manifest

NOTE = "note=5 µl Müller"


@pytest.fixture
def cp1252_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the default text codec cp1252, as on a Windows rig."""
    monkeypatch.setattr(locale, "getpreferredencoding", lambda *_: "cp1252")
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1252", raising=False)


def test_a_manifest_is_utf8_with_lf(tmp_path, cp1252_locale) -> None:
    path = tmp_path / "acquisition_manifest.yaml"
    manifest._write_yaml(path, {"metadata": {"note": NOTE}, "lines": ["a", "b"]})
    data = path.read_bytes()
    assert NOTE.encode("utf-8") in data and b"\r\n" not in data
    assert manifest._read_yaml(path)["metadata"]["note"] == NOTE


def test_a_record_file_is_utf8_with_lf(tmp_path, cp1252_locale) -> None:
    path = tmp_path / "x.json"
    _atomic_write_text(path, f'{{"m": "{NOTE}"}}\nnext\n')
    assert path.read_bytes() == f'{{"m": "{NOTE}"}}\nnext\n'.encode()


def test_an_old_windows_file_reads_as_cp1252_with_a_warning(tmp_path, caplog) -> None:
    path = tmp_path / "session.yaml"
    path.write_bytes(f"note: {NOTE}\n".encode("cp1252"))
    assert read_text(path) == f"note: {NOTE}\n"
    assert "not UTF-8" in caplog.text


def test_a_bom_is_dropped(tmp_path) -> None:
    path = tmp_path / "s.yaml"
    path.write_bytes("﻿a: 1\n".encode())
    assert read_text(path) == "a: 1\n"
