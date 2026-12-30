"""Read a v2 config tree into v3 fragments, so a v2 tree resolves like a v3 one.

A v2 tree has ``setups/<s>.yaml`` (devices, valve calibrations, cameras, hooks and
``task_overrides`` per task), ``subjects/<s>.yaml`` (identity, ``task_overrides``,
``task_state``) and ``tasks/<t>/task.yaml`` (``default`` and ``mode`` blocks of flat
task settings). v3 needs facts the v2 files do not hold: which setups share a machine,
machine and box names, which entity fills each role. Those come from a migration map;
how each v2 settings key lands in v3 comes from the alias table
(:mod:`.aliases`). Both are data kept with the config repository, passed in here.

The reader writes nothing. It returns v3 fragments, one per source (a v2 file or a
map section), labelled ``v2:<path>`` and ``map:<section>``, so the provenance of a
resolved run names the v2 file a value came from. :meth:`V2Reading.load` merges them
into a :class:`~murineshiftwork.config.loader.LoadedConfig`.

The migration map's sections used here (others are ignored):

| Section | Use |
|---|---|
| ``machines.<m>`` | ``os``, ``settings``, ``paths``, ``services``, ``devices`` (``copy:`` takes fields from a v2 block), ``boxes`` (``copy_valves:`` takes a v2 calibration block; ``ports``, ``bnc``, ``lick_sensors``) |
| ``setups.<s>`` | ``machine``, ``uses``, ``settings`` |
| ``role_maps.<t>`` | task settings written at the task level |
| ``procedures.<p>`` | ``requires``, ``settings``, ``presets``, ``from_task`` |
| ``excluded`` | ``setups``, ``machines``, ``subjects`` not read |

Nothing is dropped silently: every v2 key without an alias, every value the v3 models
cannot hold yet (a setup using several camera devices, a punish line on a port, a
calibration note) and every shared key two tasks of one setup set differently is an
:class:`Issue`, and keys bind derives or the table drops are listed as such. v2
timestamps carry no zone; the caller names the zone they were written in.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from murineshiftwork.config.errors import ConfigError
from murineshiftwork.config.loader import LoadedConfig, merge_fragments
from murineshiftwork.config.models import SCHEMA_VERSION, SERVICE_HOST_KEYS
from murineshiftwork.config.run import RunSource
from murineshiftwork.config.v2.aliases import AliasTable, Translation

_SELECTOR = re.compile(r"^(?P<key>[^\[\]]+)(\[(?P<field>\w+)=(?P<value>[^\]]+)\])?$")
_MAP_FIELDS = {"from", "copy", "copy_units"}
_BOX_KNOWN = {"ports", "bnc", "lick_sensors", "pulsepal", "valves", "id"}


@dataclass(frozen=True)
class Issue:
    """Something the reader could not carry as it was: where, and what."""

    where: str
    message: str


@dataclass
class V2Reading:
    """The v3 fragments read from a v2 tree, and what did not carry over.

    Attributes:
        fragments: ``(label, fragment)`` pairs, in merge order.
        issues: values not carried as they were.
        derived: ``<file>: <v2 key>`` to what bind derives it from.
        dropped: ``<file>: <v2 key>`` to the reason it is not carried.
    """

    fragments: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    derived: dict[str, tuple[str, ...]] = field(default_factory=dict)
    dropped: dict[str, str] = field(default_factory=dict)

    def load(self, *, root: Path | None = None) -> LoadedConfig:
        """Merge the fragments into one validated v3 document."""
        return merge_fragments(self.fragments, root=root, source=RunSource(kind="v2"))


def read_v2_tree(
    root: str | Path,
    migration_map: Mapping[str, Any],
    aliases: Mapping[str, Any] | AliasTable,
    *,
    timezone: str,
) -> V2Reading:
    """Read a v2 config tree into v3 fragments.

    Args:
        root: the v2 tree (``setups/``, ``subjects/``, ``tasks/<t>/task.yaml``).
        migration_map: the migration map (sections in the module docstring).
        aliases: the alias table, as data or loaded.
        timezone: IANA zone the v2 timestamps were written in.

    Raises:
        ConfigError: for a malformed alias table, a map entry that names a v2
            file or block that does not exist, or a v2 file that is not YAML.
    """
    root = Path(root)
    table = aliases if isinstance(aliases, AliasTable) else AliasTable(aliases)
    reader = _Reader(root, migration_map, table, ZoneInfo(timezone))
    return reader.read()


class _Reader:
    def __init__(
        self, root: Path, mmap: Mapping[str, Any], table: AliasTable, zone: ZoneInfo
    ) -> None:
        self.root = root
        self.map = mmap
        self.table = table
        self.zone = zone
        self.out = V2Reading()
        excluded = mmap.get("excluded") or {}
        self.skip = {
            k: set(excluded.get(k) or []) for k in ("setups", "machines", "subjects")
        }
        self._files: dict[str, Any] = {}
        self.procedure_tasks = {
            spec.get("from_task"): name
            for name, spec in (mmap.get("procedures") or {}).items()
            if spec.get("from_task")
        }

    def read(self) -> V2Reading:
        for name, spec in (self.map.get("machines") or {}).items():
            if name not in self.skip["machines"]:
                self._machine(name, spec)
        for name, spec in (self.map.get("setups") or {}).items():
            if name not in self.skip["setups"]:
                self._setup(name, spec)
        for task_file in sorted((self.root / "tasks").glob("*/task.yaml")):
            self._task(task_file.parent.name, task_file)
        for name, spec in (self.map.get("role_maps") or {}).items():
            self._emit(
                f"map:role_maps.{name}",
                {"tasks": {name: {"settings": {"tasks": {name: spec}}}}},
            )
        for name, spec in (self.map.get("procedures") or {}).items():
            proc = {
                k: spec[k] for k in ("requires", "settings", "presets") if k in spec
            }
            self._emit(f"map:procedures.{name}", {"procedures": {name: proc}})
        for path in sorted((self.root / "subjects").glob("*.yaml")):
            self._subject(path)
        return self.out

    # --- sources -------------------------------------------------------------------

    def _emit(self, label: str, body: dict[str, Any]) -> None:
        self.out.fragments.append((label, {"schema_version": SCHEMA_VERSION, **body}))

    def _issue(self, where: str, message: str) -> None:
        self.out.issues.append(Issue(where, message))

    def _file(self, rel: str) -> Any:
        if rel not in self._files:
            path = self.root / rel
            if not path.is_file():
                raise ConfigError(
                    f"the migration map names {rel!r}, which does not exist"
                )
            try:
                self._files[rel] = (
                    yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                )
            except yaml.YAMLError as exc:
                raise ConfigError(f"{rel}: {exc}") from exc
        return self._files[rel]

    def _select(self, reference: str) -> Any:
        """Return the v2 block a map reference names: ``<file> <a.b[name=x].c>``."""
        rel, _, selector = reference.partition(" ")
        value = self._file(rel)
        for part in selector.split("."):
            match = _SELECTOR.match(part)
            if match is None or not isinstance(value, Mapping):
                raise ConfigError(
                    f"map reference {reference!r}: cannot follow {part!r}"
                )
            value = value.get(match["key"])
            if match["field"]:
                items = [
                    i
                    for i in value or []
                    if str(i.get(match["field"])) == match["value"]
                ]
                if len(items) != 1:
                    raise ConfigError(
                        f"map reference {reference!r}: {part!r} is not one item"
                    )
                value = items[0]
            if value is None:
                raise ConfigError(f"map reference {reference!r}: {part!r} is missing")
        return value

    # --- machines ---------------------------------------------------------------------

    def _machine(self, name: str, spec: Mapping[str, Any]) -> None:
        where = f"map:machines.{name}"
        body: dict[str, Any] = {}
        for key in ("os", "settings"):
            if key in spec:
                body[key] = spec[key]
        paths = {}
        for key, value in (spec.get("paths") or {}).items():
            if isinstance(value, str):
                paths[key] = value
            else:
                self._issue(
                    f"{where}.paths.{key}", "a host path; it goes into the host file"
                )
        if paths:
            body["paths"] = paths
        services = {}
        for key, value in (spec.get("services") or {}).items():
            fields = {
                k: v
                for k, v in value.items()
                if not _is_reference(v) and k not in SERVICE_HOST_KEYS
            }
            if len(fields) != len(value):
                self._issue(
                    f"{where}.services.{key}",
                    "a host value; it goes into the host file",
                )
            services[key] = fields
        if services:
            body["services"] = services
        fit = ((spec.get("settings") or {}).get("calibration_policy") or {}).get(
            "fit_model"
        )
        body["devices"] = {
            d: self._device(s) for d, s in (spec.get("devices") or {}).items()
        }
        body["boxes"] = {
            b: self._box(f"{where}.boxes.{b}", s, fit)
            for b, s in (spec.get("boxes") or {}).items()
        }
        self._emit(where, {"machines": {name: body}})

    def _device(self, spec: Mapping[str, Any]) -> dict[str, Any]:
        device = {k: v for k, v in spec.items() if k not in _MAP_FIELDS}
        if "copy" in spec:
            block = self._select(spec["copy"])
            device.update(
                {
                    k: v
                    for k, v in block.items()
                    if k not in ("type", "port", "port_by_path")
                }
            )
        if "copy_units" in spec:
            device["units"] = self._select(spec["copy_units"])
        return device

    def _box(
        self, where: str, spec: Mapping[str, Any], fit: str | None
    ) -> dict[str, Any]:
        box: dict[str, Any] = {}
        ports = {}
        for number, port in (spec.get("ports") or {}).items():
            kept = {k: v for k, v in port.items() if k == "reward"}
            if len(kept) != len(port):
                self._issue(
                    f"{where}.ports.{number}",
                    f"port keys {sorted(set(port) - set(kept))} have no v3 field yet",
                )
            ports[number] = kept
        if ports:
            box["ports"] = ports
        for key in ("bnc", "lick_sensors"):
            if key in spec:
                box[key] = spec[key]
        if "pulsepal" in spec:
            pulsepal = spec["pulsepal"]
            if all(isinstance(v, str) for v in pulsepal.values()):
                box["pulsepal"] = pulsepal
            else:
                self._issue(
                    f"{where}.pulsepal", "nested PulsePal facts have no v3 field yet"
                )
        for key in sorted(set(spec) - _BOX_KNOWN - {"copy_valves"}):
            self._issue(f"{where}.{key}", "no v3 box field; not carried")
        substance = _substance(ports)
        if "copy_valves" in spec and substance is None:
            self._issue(
                f"{where}.copy_valves",
                "the box's ports name no single reward substance; "
                "calibrations not carried",
            )
        elif "copy_valves" in spec and substance is not None:
            box["valves"] = {
                str(n): {
                    "calibration": self._calibration(
                        spec["copy_valves"], cal, substance, fit
                    )
                }
                for n, cal in self._select(spec["copy_valves"]).items()
            }
        return box

    def _calibration(
        self, reference: str, cal: Mapping[str, Any], substance: str, fit: str | None
    ) -> dict[str, Any]:
        measured = datetime.fromisoformat(str(cal["updated"]))
        if measured.tzinfo is None:
            measured = measured.replace(tzinfo=self.zone)
        out: dict[str, Any] = {
            "substance": substance,
            "measured_at": measured.isoformat(),
            "points": [{"open_s": s, "volume_ul": ul} for s, ul in cal["points"]],
            "provenance": {"source": "migrated", "note": f"from {reference}"},
        }
        if fit:
            out["fit"] = {"model": fit}
        return out

    # --- setups -------------------------------------------------------------------------

    def _setup(self, name: str, spec: Mapping[str, Any]) -> None:
        rel = f"setups/{name}.yaml"
        uses = {}
        for role, entity in (spec.get("uses") or {}).items():
            if isinstance(entity, list):
                if len(entity) > 1:
                    self._issue(
                        f"map:setups.{name}.uses.{role}",
                        f"several entities {entity}; the setup uses the first",
                    )
                entity = entity[0]
            uses[role] = entity
        self._emit(
            f"map:setups.{name}",
            {
                "setups": {
                    name: {
                        "machine": spec["machine"],
                        "uses": uses,
                        "settings": spec.get("settings") or {},
                    }
                }
            },
        )
        if not (self.root / rel).is_file():
            return
        v2 = self._file(rel)
        settings: dict[str, Any] = {}
        if v2.get("camera_failure"):
            settings["cameras"] = {"failure": v2["camera_failure"]}
        hooks = [h for hs in (v2.get("hooks") or {}).values() for h in hs or []]
        if hooks and "hooks" not in (spec.get("settings") or {}):
            self._issue(
                f"{rel}: hooks",
                f"hooks {hooks} need a plugin key in the map's setup settings",
            )
        if v2.get("open_ephys_url"):
            self._issue(
                f"{rel}: open_ephys_url",
                "a service endpoint; the map's machine services hold it",
            )
        for task, block in (v2.get("task_overrides") or {}).items():
            self._merge_shared(
                f"{rel}: task_overrides.{task}",
                settings,
                self._translate(rel, task, block),
            )
        self._emit(f"v2:{rel}", {"setups": {name: {"settings": settings}}})

    def _merge_shared(
        self, where: str, settings: dict[str, Any], tr: Translation
    ) -> None:
        for key, value in tr.settings.items():
            if key == "tasks":
                settings.setdefault("tasks", {}).update(value)
            elif key in settings and settings[key] != value:
                self._issue(
                    where,
                    f"shared key {key!r} differs between tasks of the setup; the first is kept",
                )
            else:
                settings.setdefault(key, value)

    # --- tasks ------------------------------------------------------------------------

    def _task(self, task: str, path: Path) -> None:
        if task in self.procedure_tasks or task in self.table.procedures:
            # A procedure's site values and presets come from the map, units converted.
            return
        rel = path.relative_to(self.root).as_posix()
        data = self._file(rel)
        default = self._translate(rel, task, data.get("default") or {})
        modes = {
            m: self._translate(f"{rel} mode.{m}", task, block)
            for m, block in (data.get("mode") or {}).items()
        }
        body: dict[str, Any] = {
            "settings": default.settings,
            "modes": {m: t.settings for m, t in modes.items()},
        }
        if "requires" in default.task:
            body["requires"] = default.task["requires"]
        self._emit(f"v2:{rel}", {"tasks": {task: body}})

    # --- subjects -----------------------------------------------------------------------

    def _subject(self, path: Path) -> None:
        rel = path.relative_to(self.root).as_posix()
        data = self._file(rel)
        name = data.get("name") or path.stem
        if name in self.skip["subjects"]:
            return
        identity = {
            k: data[k]
            for k in ("project", "experiment", "comment", "aliases")
            if data.get(k) not in (None, "")
        }
        if data.get("registered"):
            identity["registered"] = str(data["registered"])
        if not name.startswith("_"):
            # a v2 name is the folder name: the key is its subject id, the rest
            # are identity fields
            from murineshiftwork.namespace.paths import parse_subject

            with contextlib.suppress(ValueError):  # a bad name fails at validation
                parsed = parse_subject(name)
                if len(parsed["fields"]) <= 1:
                    name = parsed["subject_id"]
                    identity["animal_id"] = parsed["animal_id"]
                    if parsed["tag_id"]:
                        identity["tag_id"] = parsed["tag_id"]
        settings: dict[str, Any] = {}
        for task, block in (data.get("task_overrides") or {}).items():
            tr = self._translate(rel, task, block)
            for key, value in tr.settings.items():
                if key == "tasks":
                    settings.setdefault("tasks", {}).update(value)
                elif key in settings and settings[key] != value:
                    self._issue(
                        f"{rel}: task_overrides.{task}",
                        f"shared key {key!r} differs between tasks; the first is kept",
                    )
                else:
                    settings.setdefault(key, value)
        body = {
            "identity": identity,
            "settings": settings,
            "state": {"tasks": data.get("task_state") or {}},
        }
        self._emit(f"v2:{rel}", {"subjects": {name: body}})

    def _translate(
        self, where: str, task: str, block: Mapping[str, Any]
    ) -> Translation:
        tr = self.table.translate(task, block)
        for key in tr.unmapped:
            self._issue(f"{where}: {key}", f"no alias for this {task} key; not carried")
        for key, target in tr.elsewhere.items():
            self._issue(
                f"{where}: {key}",
                f"lands at {target}, outside the settings; from the map",
            )
        for key, sources in tr.derived.items():
            self.out.derived[f"{where}: {key}"] = sources
        for key, reason in tr.dropped.items():
            self.out.dropped[f"{where}: {key}"] = reason
        return tr


def _is_reference(value: Any) -> bool:
    return isinstance(value, Mapping) and set(value) <= {"from", "host_file"}


def _substance(ports: Mapping[Any, Mapping[str, Any]]) -> str | None:
    found = {p["reward"]["substance"] for p in ports.values() if p.get("reward")}
    return found.pop() if len(found) == 1 else None
