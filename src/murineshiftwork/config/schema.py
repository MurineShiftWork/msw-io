"""Minor versions of config schema 3: which ``schema_version`` a file may declare.

A config file (a tree file, an ``-f`` file, a bundle entry) and a host file declare
``schema_version: 3`` or ``schema_version: "3.<minor>"``; ``3`` means ``3.0``. A
minor version only adds optional fields with a default, so software that reads
``3.M`` reads every ``3.N`` with ``N <= M``. It cannot read a newer minor: its
models refuse the fields it does not know, or, worse, would ignore a value whose
meaning it does not know. So a file declaring a minor above :data:`SCHEMA_MINOR` is
refused in one line, before any model sees it, naming the version to upgrade to.

A tree may mix minors across its files; the tree's version is the highest one
(``LoadedConfig.schema_minor``), recorded with each run outside its hash.

The minor is written as a string because YAML reads ``3.1`` as a float, and
``3.10`` as the same float as ``3.1``; a float version is refused with that hint.

**Adding a field in a minor version:**

1. Add the field to its model as optional, with a default that keeps today's
   behaviour (``delivery: Literal["valve", "pump"] = "valve"``).
2. Bump :data:`SCHEMA_MINOR`. Software at the older minor refuses a file declaring
   the new one with the one-line upgrade message, instead of misreading it.
3. A file that uses the field declares the new minor (``schema_version: "3.1"``);
   files that do not use it may keep their version. Writers keep writing the
   lowest version that holds what they write.
4. If existing trees need values filled in, migrate gets an upgrade step that
   writes them and the new version; otherwise no step is needed.

Removing a field or changing its meaning is a major version (4), not a minor one.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

from murineshiftwork.config.errors import SchemaVersionError

SCHEMA_MAJOR: Final = 3
"""The config schema major version this package reads and writes."""

SCHEMA_MINOR: Final = 0
"""The highest minor of config schema 3 this package reads."""

_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def schema_text(minor: int) -> str:
    """The version ``3.<minor>`` as text."""
    return f"{SCHEMA_MAJOR}.{minor}"


def schema_minor(version: Any, label: str) -> int | None:
    """The minor of a declared ``schema_version``, checked.

    ``3`` is ``3.0``; ``"3.<n>"`` is minor ``n``. Returns ``None`` when the file
    declares no version, a bool, or another major version (``4``, ``"4.0"``), so
    the caller keeps its own refusal for a file that is not schema 3.

    Raises:
        SchemaVersionError: one line naming ``label``: a float (``3.1`` unquoted),
            a malformed string, or a minor above :data:`SCHEMA_MINOR`.
    """
    if type(version) is int:
        return 0 if version == SCHEMA_MAJOR else None
    if isinstance(version, float):
        raise SchemaVersionError(
            f"{label}: schema_version {version!r} is a number; write "
            f'{SCHEMA_MAJOR} or a quoted "{SCHEMA_MAJOR}.<minor>"'
        )
    if not isinstance(version, str):
        return None
    match = _VERSION.fullmatch(version)
    if match is None:
        raise SchemaVersionError(
            f"{label}: schema_version {version!r} is malformed; write "
            f'{SCHEMA_MAJOR} or "{SCHEMA_MAJOR}.<minor>"'
        )
    major, minor = int(match[1]), int(match[2])
    if major != SCHEMA_MAJOR:
        return None
    check_supported(minor, label)
    return minor


def check_supported(minor: int, label: str) -> None:
    """Refuse a minor above :data:`SCHEMA_MINOR` in one line naming ``label``.

    Raises:
        SchemaVersionError: ``<label>: schema 3.<minor> needs a newer msw ...``.
    """
    if minor > SCHEMA_MINOR:
        raise SchemaVersionError(
            f"{label}: schema {schema_text(minor)} needs a newer msw (this one "
            f"reads up to {schema_text(SCHEMA_MINOR)}); upgrade msw"
        )


def declared_minor(fragment: Any) -> int:
    """The minor a checked fragment declares (``0`` when it declares none)."""
    if not isinstance(fragment, Mapping):
        return 0
    version = fragment.get("schema_version")
    if type(version) is int:
        return 0
    match = _VERSION.fullmatch(version) if isinstance(version, str) else None
    return int(match[2]) if match else 0


__all__ = [
    "SCHEMA_MAJOR",
    "SCHEMA_MINOR",
    "check_supported",
    "declared_minor",
    "schema_minor",
    "schema_text",
]
