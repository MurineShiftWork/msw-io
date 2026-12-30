"""Find a subject by any name it answers to.

A subject is defined once, as ``subjects.<subject_id>``. The command line names it by
that key, by its folder name (``seq001_m0001_001``, built from the key and the
identity fields by the namespace rule, never stored) or by one of its
``identity.aliases``. Each of these names exactly one subject: keys are unique, a
folder name starts with its key, and aliases are checked against both when the
config loads (:func:`~murineshiftwork.config.models.check_aliases`).

A request (an agent's) names the subject by its key only.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from typing import Literal, NamedTuple

from murineshiftwork.config.errors import UnknownNameError
from murineshiftwork.config.models import Subject, subject_dir_of

NameKind = Literal["key", "folder", "alias"]


class SubjectMatch(NamedTuple):
    """The subject a name selects.

    Attributes:
        key: the subject's key (its subject id, or a test subject's name).
        folder: its folder name, the string session paths use.
        given: the name as given.
        kind: what the name is: the key, the folder name or an alias.
    """

    key: str
    folder: str
    given: str
    kind: NameKind


def subject_names(subjects: Mapping[str, Subject]) -> dict[str, tuple[str, NameKind]]:
    """Every name ``-s`` accepts, to the subject key and what the name is."""
    names: dict[str, tuple[str, NameKind]] = {}
    for key, subject in subjects.items():
        for alias in subject.identity.aliases:
            names[alias] = (key, "alias")
    for key, subject in subjects.items():
        folder = subject_dir_of(key, subject.identity)
        if folder != key:
            names[folder] = (key, "folder")
    for key in subjects:
        names[key] = (key, "key")
    return names


def find_subject(subjects: Mapping[str, Subject], name: str) -> SubjectMatch:
    """The subject ``name`` selects: its key, its folder name or an alias.

    Raises:
        UnknownNameError: no subject answers to ``name``; names the nearest one.
    """
    names = subject_names(subjects)
    if name in names:
        key, kind = names[name]
        return SubjectMatch(
            key, subject_dir_of(key, subjects[key].identity), name, kind
        )
    close = difflib.get_close_matches(name, list(names), n=1, cutoff=0.6)
    hint = ""
    if close:
        key, kind = names[close[0]]
        hint = f"; nearest: {key}" + ("" if kind == "key" else f" ({close[0]})")
    raise UnknownNameError(f"no subject {name!r} in the config{hint}")
