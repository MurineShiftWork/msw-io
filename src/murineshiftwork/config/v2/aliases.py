"""The alias table: every v2 flat task-settings key, with its v3 path and conversion.

The table is data, kept with the config repository it describes, and read here. Its
shape::

    alias_version: 1
    common:                      # every task; a task's own entry wins
      <v2 key>: <entry>
    tasks:
      <task>:
        procedure: <name>        # a task that becomes a procedure
        keys: {<v2 key>: <entry>}
        moved: [<v2 key>, ...]           # same leaf at settings.tasks.<task>.<key>
        moved_unread: [<v2 key>, ...]    # as moved
        procedure_moved: [<v2 key>, ...] # same leaf at procedures.<p>.settings.<key>
        patterns: {<glob>: <entry>}      # "{key}" in `to` is the v2 key

An entry has a ``status``: ``moved`` and ``renamed`` (``to``, and ``convert`` when the
value changes), ``derived-at-bind`` (no config leaf; bind computes it, ``from`` names
what it reads) or ``dropped`` (``reason``). A v2 key is a dotted path of the v2
settings; a list or a mapping set as a whole is one key, so an entry may stand for a
whole subtree (``reward_perturbation.distribution``).

Every conversion in :data:`CONVERSIONS` has an exact inverse, so the same table reads
a v3 value back as its v2 value (for the equivalence check and the v2 session reader).
"""

from __future__ import annotations

import fnmatch
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from murineshiftwork.config.errors import ConfigError

Convert = Callable[[Any], Any]

STATUSES = ("moved", "renamed", "derived-at-bind", "dropped")


def _numbers(value: Any, fn: Callable[[float], float]) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int | float):
        return fn(value)
    if isinstance(value, list):
        return [_numbers(v, fn) for v in value]
    if isinstance(value, dict):
        return {k: _numbers(v, fn) for k, v in value.items()}
    return value


def _items(value: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {("amount" if k == "amount_ul" else k): v for k, v in item.items()}
        for item in value
    ]


def _items_back(value: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {("amount_ul" if k == "amount" else k): v for k, v in item.items()}
        for item in value
    ]


def _sound(value: Any) -> dict[str, Any]:
    if value == -1:
        return {"kind": "noise"}
    return {"kind": "tone", "frequency_hz": value}


def _sound_back(value: Mapping[str, Any]) -> Any:
    return -1 if value["kind"] == "noise" else value["frequency_hz"]


CONVERSIONS: Mapping[str, tuple[Convert, Convert]] = {
    "ms_to_s": (
        lambda v: _numbers(v, lambda x: x / 1000),
        lambda v: _numbers(v, lambda x: x * 1000),
    ),
    "min_to_s": (
        lambda v: _numbers(v, lambda x: x * 60),
        lambda v: _numbers(v, lambda x: x / 60),
    ),
    "percent_to_fraction": (
        lambda v: _numbers(v, lambda x: x / 100),
        lambda v: _numbers(v, lambda x: x * 100),
    ),
    "amount_ul": (lambda v: {"amount": v, "unit": "ul"}, lambda v: v["amount"]),
    "amounts_ul": (lambda v: {"unit": "ul", "amounts": v}, lambda v: v["amounts"]),
    "distribution_ul": (
        lambda v: {
            "unit": "ul",
            "by_position": {str(k): _items(items) for k, items in v.items()},
        },
        lambda v: {k: _items_back(items) for k, items in v["by_position"].items()},
    ),
    "items_amount_ul": (_items, _items_back),
    "sound_kind": (_sound, _sound_back),
}
"""Conversion name to ``(v2 to v3, v3 to v2)``."""


@dataclass(frozen=True)
class Alias:
    """One entry of the table, for one v2 key."""

    key: str
    status: str
    to: str | None = None
    convert: str | None = None
    sources: tuple[str, ...] = ()
    reason: str | None = None

    def forward(self, value: Any) -> Any:
        """Return the v3 value of a v2 value."""
        return CONVERSIONS[self.convert][0](value) if self.convert else value

    def backward(self, value: Any) -> Any:
        """Return the v2 value of a v3 value (the inverse of :meth:`forward`)."""
        return CONVERSIONS[self.convert][1](value) if self.convert else value


@dataclass
class Translation:
    """Where the v2 settings of one task went.

    Attributes:
        settings: the v3 settings envelope (``settings.`` targets).
        procedure: the procedure's flat settings (``procedures.<p>.settings.``).
        task: task fields (``task.`` targets, such as ``requires``).
        derived: v2 key to what bind derives it from; no config leaf.
        dropped: v2 key to the reason it is not carried.
        elsewhere: v2 key to a target outside the settings (an entity or the
            host file), which the migration map supplies instead.
        unmapped: v2 keys the table does not name.
    """

    settings: dict[str, Any] = field(default_factory=dict)
    procedure: dict[str, Any] = field(default_factory=dict)
    task: dict[str, Any] = field(default_factory=dict)
    derived: dict[str, tuple[str, ...]] = field(default_factory=dict)
    dropped: dict[str, str] = field(default_factory=dict)
    elsewhere: dict[str, str] = field(default_factory=dict)
    unmapped: list[str] = field(default_factory=list)


class AliasTable:
    """The alias table, with lookups per task and translation of v2 settings.

    Raises:
        ConfigError: for an entry with an unknown status or conversion, or
            without the fields its status needs.
    """

    def __init__(self, data: Mapping[str, Any]) -> None:
        self.common = {k: _entry(k, v) for k, v in (data.get("common") or {}).items()}
        self.tasks: dict[str, dict[str, Alias]] = {}
        self.patterns: dict[str, dict[str, Alias]] = {}
        self.procedures: dict[str, str] = {}
        for task, spec in (data.get("tasks") or {}).items():
            spec = spec or {}
            entries = {k: _entry(k, v) for k, v in (spec.get("keys") or {}).items()}
            procedure = spec.get("procedure")
            if procedure:
                self.procedures[task] = procedure
            for key in [*(spec.get("moved") or []), *(spec.get("moved_unread") or [])]:
                entries[key] = Alias(key, "moved", f"settings.tasks.{task}.{key}")
            for key in spec.get("procedure_moved") or []:
                entries[key] = Alias(
                    key, "moved", f"procedures.{procedure}.settings.{key}"
                )
            self.tasks[task] = entries
            self.patterns[task] = {
                glob: _entry(glob, v)
                for glob, v in (spec.get("patterns") or {}).items()
            }

    def lookup(self, task: str, key: str) -> Alias | None:
        """Return the entry for a v2 key of ``task``: the task's own, then the
        common one, then the task's patterns."""
        own = self.tasks.get(task, {})
        if key in own:
            return own[key]
        if key in self.common:
            return self.common[key]
        for glob, entry in self.patterns.get(task, {}).items():
            if fnmatch.fnmatchcase(key, glob):
                to = entry.to.replace("{key}", key) if entry.to else None
                return Alias(
                    key, entry.status, to, entry.convert, entry.sources, entry.reason
                )
        return None

    def translate(self, task: str, settings: Mapping[str, Any]) -> Translation:
        """Translate one task's nested v2 settings (a ``task_overrides.<task>`` block,
        a task file's ``default`` or one of its modes)."""
        out = Translation()
        self._walk(task, settings, (), out)
        return out

    def _walk(
        self, task: str, value: Any, path: tuple[str, ...], out: Translation
    ) -> None:
        if path:
            key = ".".join(path)
            entry = self.lookup(task, key)
            if entry is not None:
                self._place(entry, value, out)
                return
        if isinstance(value, Mapping) and value:
            for k, v in value.items():
                self._walk(task, v, (*path, str(k)), out)
        elif path:
            out.unmapped.append(".".join(path))

    def _place(self, entry: Alias, value: Any, out: Translation) -> None:
        if entry.status == "derived-at-bind":
            out.derived[entry.key] = entry.sources
            return
        if entry.status == "dropped":
            out.dropped[entry.key] = entry.reason or ""
            return
        assert entry.to is not None
        root, *rest = entry.to.split(".")
        converted = entry.forward(value)
        if root == "settings":
            _put(out.settings, rest, converted)
        elif root == "procedures" and rest[1:2] == ["settings"]:
            _put(out.procedure, rest[2:], converted)
        elif root == "task":
            _put(out.task, rest, converted)
        else:
            out.elsewhere[entry.key] = entry.to


def _entry(key: str, data: Mapping[str, Any]) -> Alias:
    status = data.get("status")
    if status not in STATUSES:
        raise ConfigError(f"alias {key!r}: unknown status {status!r}")
    to, convert = data.get("to"), data.get("convert")
    if status in ("moved", "renamed") and not to:
        raise ConfigError(f"alias {key!r}: status {status} needs 'to'")
    if convert is not None and convert not in CONVERSIONS:
        raise ConfigError(f"alias {key!r}: unknown conversion {convert!r}")
    return Alias(
        key=key,
        status=status,
        to=to,
        convert=convert,
        sources=tuple(data.get("from") or ()),
        reason=data.get("reason"),
    )


def _put(target: dict[str, Any], path: list[str], value: Any) -> None:
    for key in path[:-1]:
        nxt = target.get(key)
        if not isinstance(nxt, dict):
            nxt = target[key] = {}
        target = nxt
    leaf = path[-1]
    if isinstance(value, dict) and isinstance(target.get(leaf), dict):
        target[leaf].update(value)
    elif isinstance(target.get(leaf), dict) and not isinstance(value, dict):
        raise ConfigError(f"alias target {'.'.join(path)} holds a mapping already")
    else:
        target[leaf] = value
