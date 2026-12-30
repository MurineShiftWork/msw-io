"""Stable entity ids and subject keys.

Names are the keys of the config collections and may change; an ``id`` is generated
once (by the migration or when an entity is created) and never changes, so history
follows the id across renames and two config sources can hold entities of the same
name. The id is ``<prefix>-<token>``, with the prefix naming the kind of entity
(``mch``, ``stp``, ``box``, ``dev``, ``sub``) and a lower-case alphanumeric token.

A subject's key is its subject id, the full namespace tag (``<seq>_<animal>[_<tag>]``),
checked only for compliance with the namespace's own parser. Keys starting with ``_``
are test subjects (``_test_subject``), which the namespace keeps apart from real
subjects, and are not checked.
"""

from __future__ import annotations

import re
import uuid
from typing import Final, Literal

EntityKind = Literal["machine", "setup", "box", "device", "subject"]

ID_PREFIXES: Final[dict[EntityKind, str]] = {
    "machine": "mch",
    "setup": "stp",
    "box": "box",
    "device": "dev",
    "subject": "sub",
}
"""Id prefix per entity kind."""

_TOKEN = re.compile(r"^[0-9a-z]{4,32}$")
_NEW_TOKEN_LENGTH = 12


def new_entity_id(kind: EntityKind) -> str:
    """Return a new random id for an entity of ``kind`` (``dev-3f2c9a1e7b04``)."""
    return f"{ID_PREFIXES[kind]}-{uuid.uuid4().hex[:_NEW_TOKEN_LENGTH]}"


def check_entity_id(value: str, kind: EntityKind) -> str:
    """Return ``value`` when it is a well-formed id for ``kind``.

    Raises:
        ValueError: when the prefix is not the one of ``kind`` or the token is not
            4 to 32 lower-case letters and digits.
    """
    prefix, _, token = value.partition("-")
    expected = ID_PREFIXES[kind]
    if prefix != expected or not _TOKEN.match(token):
        raise ValueError(
            f"{kind} id {value!r} must be '{expected}-' followed by 4 to 32 "
            "lower-case letters and digits"
        )
    return value


def check_subject_key(key: str) -> str:
    """Return ``key`` when it is a subject id (``seq001``) or a test subject (``_x``).

    The key of ``subjects.<key>`` is the subject's id and the only place it is
    written; the folder name is built from it and the identity fields
    (:func:`murineshiftwork.namespace.paths.subject_dir`).

    Raises:
        ValueError: naming the key, with the fields to write when the key is a whole
            folder name (``seq001_m0001_001``).
    """
    if key.startswith("_"):
        return key
    from murineshiftwork.namespace.paths import get_msw_builder, parse_subject

    try:
        get_msw_builder().validate_field("subject_id", key)
    except ValueError:
        pass
    else:
        return key
    try:
        parsed = parse_subject(key)
    except ValueError:
        raise ValueError(
            f"subject key {key!r} is not a subject id (letters then digits, e.g. "
            "seq001) or a test subject (_name)"
        ) from None
    tag = f", tag_id: {parsed['tag_id']!r}" if parsed["tag_id"] else ""
    raise ValueError(
        f"subject key {key!r} is a folder name; the key is the subject id: "
        f"{parsed['subject_id']}: {{identity: {{animal_id: {parsed['animal_id']}{tag}}}}}"
    )
