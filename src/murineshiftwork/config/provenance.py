"""Where every value of a resolved run came from.

:func:`~murineshiftwork.config.resolve.resolve` returns a :class:`Resolution`: the
frozen, hashed :class:`~murineshiftwork.config.run.ResolvedRun` and a
:class:`Provenance` map with, for every payload leaf, its origin and the values it
replaced on its way up. The run itself carries only the winner per leaf
(``ResolvedRun.provenance``, a :class:`~murineshiftwork.config.run.Source`), outside
its hash; the chain of replaced values stays out of the payload. Two resolutions of
the same config from different file layouts give the same hash and differ only in
their provenance.

**Coverage.** The map has one entry per leaf of the payload as JSON data
(``ResolvedRun.model_dump(mode="json")`` without ``provenance`` itself), keyed by its
JSON pointer. A leaf is a scalar, a list or an empty mapping; lists are never split,
because a list is set and replaced whole. :meth:`Provenance.check_covers` checks that
the keys are exactly the payload's leaves.

**Origins.** Each leaf names the origin of its value (:class:`ValueOrigin`):

| ``kind`` | ``level`` | ``origin`` | ``key`` |
|---|---|---|---|
| ``package`` | ``defaults`` (``preset`` for a package preset) | ``pkg:<dist>==<version>:<name>`` | pointer into the package defaults |
| ``model`` | ``defaults`` | ``model:<name>`` | pointer into the model's defaults |
| ``config`` | ``machine`` ... ``subject``, ``state``, ``procedure``, ``preset`` | file label (``cli:-f[<n>]:<name>`` for a ``-f`` file), or ``None`` for an in-memory document | pointer into the config document |
| ``request`` | the level it was set at (``run``, or ``setup`` for ``--set setup:...``) | ``cli:--set`` for overrides, ``request`` for the run's names and ids | pointer into the request |
| ``resolver`` | ``None`` | ``None`` | ``None``: made by the resolver (hashes, versions, secret names, the payload's own declaration) |

``line`` is the 1-based line in the file when the value came from a file read from
disk. ``file`` repeats ``origin`` for values from a file and is ``None`` otherwise.

``overrode`` lists, newest first, every value the winning value replaced on its way
up: other files of the same level (a later file wins), then lower levels. Each entry
carries the replaced value and its own key path, which differs from the leaf's when a
whole mapping replaced a scalar or the other way round.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Annotated, Any, Final, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict

from murineshiftwork.config.errors import ConfigError
from murineshiftwork.config.frozen import FrozenDict, freeze
from murineshiftwork.config.merge import KeyPath, iter_leaves, to_pointer
from murineshiftwork.config.run import Level, ResolvedRun, Source

OriginKind = Literal["package", "model", "config", "request", "resolver"]
"""What supplied a value: package defaults, model defaults, the config, the request,
the resolver."""


class ValueOrigin(BaseModel):
    """One origin of a value: the level, what supplied it, where and on which line.

    Attributes:
        kind: what supplied the value (see the module table).
        level: the config level, or ``None`` for values the resolver made.
        origin: the label of what supplied it (see the module table).
        key: JSON pointer to the value where it was written: into the config
            document (``/setups/setup-a/settings/barcode/bits``), the package
            defaults or the request.
        line: 1-based line in the file, when it came from a file read from disk.
        file: the file label when the value came from a file, else ``None``.
        value: the value written there. Set on replaced values; on the winning
            origin the value is the payload's.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: OriginKind
    level: Level | None = None
    origin: str | None = None
    key: str | None = None
    line: int | None = None
    file: str | None = None
    value: Annotated[Any, AfterValidator(freeze)] = None

    def to_source(self) -> Source:
        """Return the winner record the payload carries for this origin."""
        return Source(
            level=self.level,
            origin=self.origin,
            key=self.key,
            line=self.line,
            file=self.file,
        )


class LeafProvenance(BaseModel):
    """Provenance of one payload leaf: its origin and what it replaced, newest first."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    origin: ValueOrigin
    overrode: tuple[ValueOrigin, ...] = ()

    @property
    def level(self) -> Level | None:
        """The level of the winning value."""
        return self.origin.level

    @property
    def file(self) -> str | None:
        """The file of the winning value, if it came from one."""
        return self.origin.file


class Provenance(Mapping[str, LeafProvenance]):
    """JSON pointer of each payload leaf to its :class:`LeafProvenance`; read-only.

    Iterates in pointer order. ``for_prefix("/settings/barcode")`` narrows to a
    subtree; :meth:`to_data` gives plain JSON data, for storing beside the run.
    """

    __slots__ = ("_entries",)

    def __init__(self, entries: Mapping[str, LeafProvenance]) -> None:
        self._entries: Mapping[str, LeafProvenance] = FrozenDict(
            sorted(entries.items())
        )

    def __getitem__(self, pointer: str) -> LeafProvenance:
        return self._entries[pointer]

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def __repr__(self) -> str:
        return f"Provenance({len(self)} leaves)"

    def __eq__(self, other: object) -> bool:
        if isinstance(other, Provenance):
            return dict(self._entries) == dict(other._entries)
        return NotImplemented

    __hash__ = None  # type: ignore[assignment]

    def for_prefix(self, prefix: str) -> Provenance:
        """Return the entries at ``prefix`` and below it (a JSON pointer)."""
        return Provenance(
            {
                k: v
                for k, v in self._entries.items()
                if k == prefix or k.startswith(prefix.rstrip("/") + "/")
            }
        )

    def check_covers(self, run: ResolvedRun) -> None:
        """Check that the keys are exactly the leaves of ``run`` as JSON data.

        Raises:
            ConfigError: naming the leaves without provenance and the entries
                that are not leaves.
        """
        leaves = set(payload_leaves(run))
        missing = sorted(leaves - set(self))
        extra = sorted(set(self) - leaves)
        if missing or extra:
            raise ConfigError(
                f"provenance does not match the payload: missing {missing[:10]}, "
                f"not leaves {extra[:10]}"
            )

    def winners(self) -> dict[str, Source]:
        """Return the winner record per leaf, as ``ResolvedRun.provenance`` holds it."""
        return {k: v.origin.to_source() for k, v in self._entries.items()}

    def to_data(self) -> dict[str, Any]:
        """Return the map as JSON data: pointer to ``{origin, overrode}``."""
        return {k: v.model_dump(mode="json") for k, v in self._entries.items()}

    @classmethod
    def from_data(cls, data: Mapping[str, Any]) -> Provenance:
        """Build the map from :meth:`to_data` output."""
        return cls({k: LeafProvenance.model_validate(v) for k, v in data.items()})


def iter_payload_leaves(
    value: Any, path: KeyPath = ()
) -> Iterator[tuple[KeyPath, Any]]:
    """Yield the leaves of a payload, as :func:`iter_leaves` but stepping into a
    device's lists of mappings (a camera's groups and units), keyed by index.

    A device list is written in one file and replaced whole, so each item's keys
    trace to that file; an inlined file inside a group keeps its own provenance.
    Settings lists stay single leaves, as they merge.
    """
    for leaf, item in iter_leaves(value, path):
        if (
            leaf[:1] == ("devices",)
            and isinstance(item, list)
            and item
            and all(isinstance(x, Mapping) for x in item)
        ):
            for i, sub in enumerate(item):
                yield from iter_payload_leaves(sub, (*leaf, str(i)))
        else:
            yield leaf, item


def payload_leaves(run: ResolvedRun) -> dict[str, Any]:
    """Return JSON pointer to value for every leaf of ``run`` as JSON data, leaving
    out ``provenance`` itself."""
    data = run.model_dump(mode="json", exclude={"provenance"})
    return {to_pointer(path): value for path, value in iter_payload_leaves(data)}


ESSENTIAL_PARAMETERS: Final[tuple[str, ...]] = (
    "/devices",
    "/boxes",
    "/uses",
    "/settings/barcode",
    "/settings/cameras",
    "/settings/hooks",
    "/namespace",
)
"""Payload subtrees (JSON pointers) whose overrides a run reports: hardware and its
ports, boxes with their valves, which entity fills each role, cameras, the sync
barcode, hooks, and the namespace that names the run's folders. The one list :func:`essential_overrides` and every summary use.
A valve's calibration inside ``/boxes`` is measured state, not an override
(:func:`is_measured_leaf`)."""


def is_essential(pointer: str) -> bool:
    """Whether a payload leaf lies in one of :data:`ESSENTIAL_PARAMETERS` and is
    not measured state."""
    return not is_measured_leaf(pointer) and any(
        pointer == prefix or pointer.startswith(prefix + "/")
        for prefix in ESSENTIAL_PARAMETERS
    )


def is_measured_leaf(pointer: str) -> bool:
    """Whether a payload leaf lies in a valve's calibration
    (``/boxes/<box>/valves/<n>/calibration``).

    Only a state source writes a calibration (a config file replacing one is
    refused at load), so a calibration replacing the machine file's valve entry is
    a measurement taking effect, not a choice of the config: it goes to the run
    like any value and is left out of the override report.
    """
    parts = pointer.split("/")
    return (
        len(parts) >= 6
        and parts[1] == "boxes"
        and parts[3] == "valves"
        and parts[5] == "calibration"
    )


def _where(origin: ValueOrigin) -> str:
    where = origin.file or origin.origin or origin.kind
    return f"{where}:{origin.line}" if origin.line else where


class Override(BaseModel):
    """An essential parameter whose value replaced one written in a config file or
    on the command line.

    Attributes:
        pointer: the payload leaf.
        value: the value in force.
        origin: where the value in force came from.
        replaced: the replaced values written in a file or on the command line,
            newest first, each with its origin (file and line) and value.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    pointer: str
    value: Annotated[Any, AfterValidator(freeze)] = None
    origin: ValueOrigin
    replaced: tuple[ValueOrigin, ...]

    def describe(self) -> str:
        """One line: the value, its level and origin, and what it replaced."""
        older = "; ".join(f"{o.value!r} ({o.level} {_where(o)})" for o in self.replaced)
        return (
            f"{self.pointer} = {self.value!r} ({self.origin.level} "
            f"{_where(self.origin)}) replaced {older}"
        )


def essential_overrides(
    run: ResolvedRun, provenance: Mapping[str, LeafProvenance]
) -> tuple[Override, ...]:
    """Every essential leaf (:data:`ESSENTIAL_PARAMETERS`) whose value replaced a
    value written in a config file or on the command line.

    Replacing a package or model default is what a config is for, so it is not
    listed; replacing what a lower level, another file or an earlier ``-f`` file
    wrote is.
    """
    values = payload_leaves(run)
    out = []
    for pointer, leaf in provenance.items():
        if not is_essential(pointer):
            continue
        replaced = tuple(
            o for o in leaf.overrode if o.kind == "request" or o.file is not None
        )
        if replaced:
            out.append(
                Override(
                    pointer=pointer,
                    value=values.get(pointer),
                    origin=leaf.origin,
                    replaced=replaced,
                )
            )
    return tuple(out)


class Resolution:
    """What :func:`~murineshiftwork.config.resolve.resolve` returns.

    Attributes:
        run: the frozen, hashed payload that is sent, stored and bound.
        provenance: where every leaf of ``run`` came from; never hashed.
        state_source: for a session, the label of the source the subject's state
            came from (a ``state/`` file of the tree, a subject's file, an ``-f``
            file or a request's state entry), where its update after the run
            belongs; ``None`` when no source holds state for the subject or the
            resolve does not record it.
    """

    __slots__ = ("provenance", "run", "state_source")

    def __init__(
        self,
        run: ResolvedRun,
        provenance: Provenance,
        state_source: str | None = None,
    ) -> None:
        self.run = run
        self.provenance = provenance
        self.state_source = state_source

    def __repr__(self) -> str:
        return f"Resolution(run={self.run.run_id}, {self.provenance!r})"

    @property
    def overrides(self) -> tuple[Override, ...]:
        """Essential parameters that replaced a value written in a config file or
        on the command line (:func:`essential_overrides`), for a run's summary and
        ``run.json`` (``[o.model_dump(mode="json") for o in overrides]``)."""
        return essential_overrides(self.run, self.provenance)

    def __iter__(self) -> Iterator[Any]:
        """Unpack as ``run, provenance = resolve(...)``."""
        return iter((self.run, self.provenance))
