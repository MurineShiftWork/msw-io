"""Find a subject by any name it answers to.

A subject is defined once, as ``subjects.<subject_id>``. The command line names it by
that key, by its folder name (``seq001_m0001_001``, built from the key and the
identity fields by the rule of the namespace the run uses, never stored) or by one
of its ``identity.aliases``. Keys are unique and an alias is never another
subject's key or alias (checked when the config loads,
:func:`~murineshiftwork.config.models.check_aliases`); a folder name depends on the
namespace, so a name that is one subject's folder name and another's key or alias
is refused when it is looked up.

A request (an agent's) names the subject by its key only.
"""

from __future__ import annotations

import difflib
from collections.abc import Mapping
from typing import Any, Literal, NamedTuple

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


def subject_names(
    subjects: Mapping[str, Subject], namespace: Any = None
) -> dict[str, tuple[str, NameKind]]:
    """Every name ``-s`` accepts, to the subject key and what the name is.

    Folder names are built by ``namespace`` (the built-in one when not given); a
    subject whose fields do not build one under it is left out of the folder
    names (the run refuses it when it is selected). A name two subjects answer to
    is left out too (:func:`find_subject` refuses it).
    """
    names: dict[str, tuple[str, NameKind]] = {}
    for key, folder in _folders(subjects, namespace).items():
        if folder != key:
            names[folder] = (key, "folder")
    for key, subject in subjects.items():
        for alias in subject.identity.aliases:
            names[alias] = (key, "alias")
    for key in subjects:
        names[key] = (key, "key")
    for name in _ambiguous(subjects, namespace):
        names.pop(name, None)
    return names


def _folders(subjects: Mapping[str, Subject], namespace: Any) -> dict[str, str]:
    out = {}
    for key, subject in subjects.items():
        try:
            out[key] = subject_dir_of(key, subject.identity, namespace)
        except ValueError:
            continue
    return out


def _ambiguous(subjects: Mapping[str, Subject], namespace: Any) -> dict[str, list[str]]:
    """Names more than one subject answers to (a folder name equal to another
    subject's key or alias), to those subjects."""
    owners: dict[str, set[str]] = {}
    for key, folder in _folders(subjects, namespace).items():
        owners.setdefault(folder, set()).add(key)
    for key, subject in subjects.items():
        owners.setdefault(key, set()).add(key)
        for alias in subject.identity.aliases:
            owners.setdefault(alias, set()).add(key)
    return {name: sorted(keys) for name, keys in owners.items() if len(keys) > 1}


def find_subject(
    subjects: Mapping[str, Subject], name: str, namespace: Any = None
) -> SubjectMatch:
    """The subject ``name`` selects: its key, its folder name under ``namespace``
    (the built-in one when not given) or an alias.

    Raises:
        UnknownNameError: no subject answers to ``name`` (names the nearest one), or
            two do.
    """
    both = _ambiguous(subjects, namespace).get(name)
    if both:
        raise UnknownNameError(
            f"subject name {name!r} names subjects {both} under namespace "
            f"{_label(namespace)}; rename an alias"
        )
    names = subject_names(subjects, namespace)
    if name in names:
        key, kind = names[name]
        return SubjectMatch(
            key, subject_dir_of(key, subjects[key].identity, namespace), name, kind
        )
    close = difflib.get_close_matches(name, list(names), n=1, cutoff=0.6)
    hint = ""
    if close:
        key, kind = names[close[0]]
        hint = f"; nearest: {key}" + ("" if kind == "key" else f" ({close[0]})")
    raise UnknownNameError(f"no subject {name!r} in the config{hint}")


def _label(namespace: Any) -> str:
    if namespace is None:
        from murineshiftwork.namespace.in_use import builtin_namespace

        namespace = builtin_namespace()
    return namespace.label
