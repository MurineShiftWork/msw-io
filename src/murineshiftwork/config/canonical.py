"""Canonical JSON (RFC 8785, JCS) and the content hashes built on it.

A hash that identifies what ran must come out the same in every tool that recomputes
it, including tools not written in Python. RFC 8785 fixes the parts that plain
``json.dumps(sort_keys=True)`` leaves to the implementation: keys sorted by UTF-16
code units, the ECMAScript number format (``3`` and ``3.0`` are both ``3``, ``1e21``
is ``1e+21``), and the string escapes. The serialiser is the ``rfc8785`` package.

Integers beyond 2**53 and non-finite floats have no JCS form and are refused rather
than rounded.
"""

from __future__ import annotations

import hashlib
from typing import Any

import rfc8785

from murineshiftwork.config.errors import ConfigError


def canonical_json(value: Any) -> str:
    """Return the RFC 8785 canonical JSON text of ``value``.

    Raises:
        ConfigError: for a value with no canonical form (NaN or infinity, an
            integer beyond 2**53, a non-string key, an object that is not JSON).
    """
    return canonical_bytes(value).decode("utf-8")


def canonical_bytes(value: Any) -> bytes:
    """Return the RFC 8785 canonical JSON of ``value`` as UTF-8 bytes.

    Raises:
        ConfigError: as :func:`canonical_json`.
    """
    try:
        return rfc8785.dumps(value)
    except rfc8785.CanonicalizationError as exc:
        raise ConfigError(f"value has no canonical JSON form: {exc}") from exc


def sha256_hex(value: Any) -> str:
    """Return the sha256 hex digest of the canonical JSON of ``value``."""
    return hashlib.sha256(canonical_bytes(value)).hexdigest()
