"""Text files are UTF-8; files from older Windows writers may be cp1252.

Every writer in this package states ``encoding="utf-8"`` (and ``newline="\\n"``, so the
bytes match on every OS). Readers of session files go through :func:`read_text`: it
reads UTF-8 (a BOM is dropped) and, for a file an earlier version wrote on Windows in
the locale codepage, falls back to cp1252 with a warning instead of failing on it.
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger(__name__)


def read_text(path: str | Path) -> str:
    """The text of ``path``: UTF-8, else cp1252 (old Windows files) with a warning."""
    data = Path(path).read_bytes()
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        log.warning(
            "%s is not UTF-8; read as cp1252 (written on Windows before 2.0)", path
        )
        return data.decode("cp1252", errors="replace")
