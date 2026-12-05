"""Immutable JSON data for the resolved run.

A resolved run is hashed once and then sent, stored and bound. Pydantic's
``frozen=True`` only stops attribute assignment; the nested dicts and lists inside a
field stay mutable, so ``run.settings["x"] = 1`` would change a hashed payload. The
payload's data fields therefore hold :class:`FrozenDict` and tuples, built as deep
copies, so a run never shares a mutable object with the config it came from, and
nothing can change it after the hash is taken.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NoReturn


class FrozenDict(dict[str, Any]):
    """A ``dict`` that refuses every change after construction.

    It stays a ``dict`` subclass so JSON and canonical-JSON serialisers, pydantic
    and equality with plain dicts work unchanged.
    """

    __slots__ = ()

    def _refuse(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise TypeError("resolved run data is read-only")

    __setitem__ = _refuse
    __delitem__ = _refuse
    __ior__ = _refuse
    clear = _refuse
    pop = _refuse
    popitem = _refuse
    setdefault = _refuse
    update = _refuse

    def __copy__(self) -> FrozenDict:
        return self

    def __deepcopy__(self, memo: dict[int, Any]) -> FrozenDict:
        return self

    def __reduce__(self) -> tuple[Any, ...]:
        return (FrozenDict, (dict(self),))

    def thaw(self) -> dict[str, Any]:
        """Return a mutable deep copy (plain dicts and lists)."""
        return thaw(self)  # type: ignore[no-any-return]


def freeze(value: Any) -> Any:
    """Return a deep, immutable copy: mappings as :class:`FrozenDict`, lists as tuples."""
    if isinstance(value, Mapping):
        return FrozenDict({str(k): freeze(v) for k, v in value.items()})
    if isinstance(value, list | tuple):
        return tuple(freeze(v) for v in value)
    return value


def thaw(value: Any) -> Any:
    """Return a mutable deep copy of frozen data: plain dicts and lists."""
    if isinstance(value, Mapping):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [thaw(v) for v in value]
    return value
