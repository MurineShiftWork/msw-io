"""Deep merge of nested mappings with per-leaf provenance.

Mappings merge by key path and the later value wins. Anything that is not a mapping
(scalars, lists, ``None``) is a leaf and replaces the earlier value whole: lists are
never concatenated. An empty mapping merged onto a mapping changes nothing; where
nothing was before, it is a leaf and records where it came from.

``None`` (YAML ``null``) is a value like any other: it replaces what was below it.
To say "this file or level sets nothing here", a config writes the inherit marker,
the reserved string ``<inherit>`` (:data:`INHERIT`), as the value of a key:

- between files of one config (:func:`deep_merge` with ``inherit="drop"``), the
  marker removes what earlier files set at that key, so the level shows the value of
  the level below; with nothing earlier, the key is simply absent;
- between levels (``inherit="keep"``), the marker keeps the value of the level below,
  exactly as leaving the key out does.

The marker is a plain string so that it reads the same in YAML, JSON and on a
command line. It never survives a merge, so a merged document or a resolved run never
contains it, and it cannot be a list item.

Provenance is a flat dict from key path (a tuple of string keys) to an opaque label.
When a value replaces a subtree, every recorded path below it is dropped first, so the
provenance always describes exactly the leaves of the merged result.

What a merge replaced is kept on request (``history``): for every leaf of the result,
the leaves it replaced, newest first, each with its own key path, label and value. A
leaf replaces another when one path is equal to, above or below the other: a scalar
replacing a mapping replaces every leaf below it, and a mapping replacing a scalar
replaces it for every leaf it brings. Removing a value with the inherit marker is not
a replacement and leaves no history.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any, Final, Generic, Literal, TypeVar

KeyPath = tuple[str, ...]
L = TypeVar("L")


@dataclass(frozen=True)
class Replaced(Generic[L]):
    """A leaf that a merge replaced: where it was, its label and its value."""

    path: KeyPath
    label: L
    value: Any


History = dict[KeyPath, list[Replaced[L]]]
"""Leaf path to the leaves it replaced, newest first."""

MergeAction = Literal["set", "inherit", "cleared"]
"""What a merge did at a key: wrote a leaf, met an inherit marker that removed
nothing (or kept the level below), or met one that removed an earlier value."""


@dataclass(frozen=True)
class MergeEvent(Generic[L]):
    """One thing a merge did, in merge order: the key path, the label of the source
    that did it, the action, and the value written (``None`` for a marker)."""

    path: KeyPath
    label: L
    action: MergeAction
    value: Any = None


INHERIT: Final = "<inherit>"
"""The inherit marker: this file or level sets nothing at this key."""


def is_inherit(value: Any) -> bool:
    """Return whether ``value`` is the inherit marker."""
    return isinstance(value, str) and value == INHERIT


def to_jsonable(value: Any) -> Any:
    """Return ``value`` as JSON-native data: string keys, ISO dates, lists for tuples.

    Applied to every fragment before merging, so key paths, provenance and the
    resolved payload use the same spelling as the payload after a JSON round trip
    (a YAML key ``4`` and the JSON key ``"4"`` are the same path).

    Raises:
        TypeError: for a value with no JSON form (a set, bytes, an object), or a
            key that is not a string or an integer.
        ValueError: for a NaN or infinite float, or two keys of one mapping that
            are equal once written as strings (``1`` and ``"1"``).
    """
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if isinstance(k, bool) or not isinstance(k, str | int):
                raise TypeError(f"config keys must be strings or integers, not {k!r}")
            key = str(k)
            if key in out:
                raise ValueError(f"config keys collide when written as strings: {k!r}")
            out[key] = to_jsonable(v)
        return out
    if isinstance(value, list | tuple):
        if any(is_inherit(v) for v in value):
            raise ValueError("the inherit marker cannot be a list item")
        return [to_jsonable(v) for v in value]
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"config value {value!r} is not a finite number")
    if value is None or isinstance(value, str | bool | int | float):
        return value
    raise TypeError(f"config value of type {type(value).__name__} has no JSON form")


def iter_leaves(value: Any, path: KeyPath = ()) -> Iterator[tuple[KeyPath, Any]]:
    """Yield ``(key path, value)`` for every leaf of a nested mapping."""
    if isinstance(value, Mapping) and value:
        for k, v in value.items():
            yield from iter_leaves(v, (*path, str(k)))
    else:
        yield path, value


def deep_merge(
    dst: dict[str, Any],
    src: Mapping[str, Any],
    provenance: dict[KeyPath, L],
    label: L | Callable[[KeyPath], L],
    path: KeyPath = (),
    *,
    inherit: Literal["drop", "keep"],
    history: History[L] | None = None,
    events: list[MergeEvent[L]] | None = None,
) -> None:
    """Merge ``src`` into ``dst`` in place and record ``label`` for each leaf written.

    Args:
        dst: merged result so far; mutated.
        src: mapping merged on top; never mutated (subtrees are copied).
        provenance: key path to label for every leaf of ``dst``; mutated.
        label: the label of ``src``, or a function from a leaf's full key path to its
            label when the leaves of ``src`` come from different places.
        path: key path of ``dst`` inside the document the provenance describes.
        inherit: what the inherit marker in ``src`` does to a value already in
            ``dst``: ``"drop"`` removes it (merging files of one level), ``"keep"``
            keeps it (merging levels).
        history: when given, leaf path to the leaves it replaced; mutated. Kept in
            step with ``provenance``: a dropped leaf takes its history along.
        events: when given, every set, inherit and clear is appended in order,
            so the full chain at a key can be rebuilt later; mutated.
    """
    for k, v in src.items():
        key = str(k)
        p = (*path, key)
        if is_inherit(v):
            cleared = inherit == "drop" and key in dst
            if cleared:
                del dst[key]
                _drop_below(provenance, p)
                if history is not None:
                    _drop_below(history, p)
            if events is not None:
                events.append(
                    MergeEvent(p, _label(label, p), "cleared" if cleared else "inherit")
                )
            continue
        if isinstance(v, Mapping) and isinstance(dst.get(key), dict):
            if not v:
                continue
            # an empty mapping is a leaf of its own, replaced by what merges into it
            replaced = [] if dst[key] else take_leaves(dst[key], p, provenance, history)
            deep_merge(
                dst[key],
                v,
                provenance,
                label,
                p,
                inherit=inherit,
                history=history,
                events=events,
            )
            attach_replaced(replaced, dst[key], p, history)
            continue
        replaced = take_leaves(dst[key], p, provenance, history) if key in dst else []
        if events is not None:
            for marker in _markers(v, p):
                events.append(MergeEvent(marker, _label(label, marker), "inherit"))
        dst[key] = _copy(v)
        for leaf, value in iter_leaves(dst[key], p):
            provenance[leaf] = _label(label, leaf)
            if events is not None:
                events.append(MergeEvent(leaf, provenance[leaf], "set", value))
        attach_replaced(replaced, dst[key], p, history)


def _markers(value: Any, path: KeyPath) -> Iterator[KeyPath]:
    """Yield the paths of inherit markers inside a mapping copied whole."""
    if isinstance(value, Mapping):
        for k, v in value.items():
            if is_inherit(v):
                yield (*path, str(k))
            else:
                yield from _markers(v, (*path, str(k)))


def _label(label: L | Callable[[KeyPath], L], path: KeyPath) -> L:
    return label(path) if callable(label) else label


def take_leaves(
    old: Any,
    path: KeyPath,
    provenance: dict[KeyPath, L],
    history: History[L] | None,
) -> list[Replaced[L]]:
    """Drop the leaves of ``old`` at ``path`` and return them, with their history."""
    taken: list[Replaced[L]] = []
    for leaf, value in iter_leaves(old, path):
        if leaf in provenance:
            taken.append(Replaced(leaf, provenance[leaf], value))
            if history is not None:
                taken += history.pop(leaf, [])
    _drop_below(provenance, path)
    if history is not None:
        _drop_below(history, path)
    return taken


def attach_replaced(
    replaced: list[Replaced[L]],
    new: Any,
    path: KeyPath,
    history: History[L] | None,
) -> None:
    """Record ``replaced`` against every new leaf it shares a branch with."""
    if history is None or not replaced:
        return
    for leaf, _ in iter_leaves(new, path):
        related = [r for r in replaced if _related(leaf, r.path)]
        if related:
            history[leaf] = related + history.get(leaf, [])


def _related(a: KeyPath, b: KeyPath) -> bool:
    n = min(len(a), len(b))
    return a[:n] == b[:n]


def _copy(value: Any) -> Any:
    """Copy nested data, leaving out inherit markers (nothing below them to keep)."""
    if isinstance(value, Mapping):
        return {str(k): _copy(v) for k, v in value.items() if not is_inherit(v)}
    if isinstance(value, list):
        return [_copy(v) for v in value]
    return value


def _drop_below(provenance: dict[KeyPath, Any], prefix: KeyPath) -> None:
    n = len(prefix)
    for key in [key for key in provenance if key[:n] == prefix]:
        del provenance[key]


def get_path(value: Mapping[str, Any], path: KeyPath) -> Any:
    """Return the value at ``path``, or ``None`` when any key on the way is missing."""
    cur: Any = value
    for key in path:
        if not isinstance(cur, Mapping) or key not in cur:
            return None
        cur = cur[key]
    return cur


def to_pointer(path: KeyPath) -> str:
    """Return the JSON pointer (RFC 6901) for a key path: ``("a", "b/c")`` is ``/a/b~1c``."""
    return "".join("/" + k.replace("~", "~0").replace("/", "~1") for k in path)


def from_pointer(pointer: str) -> KeyPath:
    """Return the key path of a JSON pointer; the inverse of :func:`to_pointer`."""
    if not pointer:
        return ()
    if not pointer.startswith("/"):
        raise ValueError(f"not a JSON pointer: {pointer!r}")
    return tuple(
        k.replace("~1", "/").replace("~0", "~") for k in pointer[1:].split("/")
    )
