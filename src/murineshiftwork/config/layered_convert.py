"""Convert today's schema 3 fragments to the master-document shape of :mod:`.layered`.

Each fragment is converted on its own, so a converted tree keeps its file layout and
its provenance labels, except where the single-owner rule needs a split:

- a task's blocks lose their nesting: ``tasks.t.settings.tasks.t.X`` becomes
  ``tasks.t.settings.X`` and ``tasks.t.modes.m.tasks.t.X`` becomes
  ``tasks.t.modes.m.X`` (core keys stay as they are);
- an owner's task and procedure settings become top-level overlay sections of its
  file: ``settings.tasks.t`` and a setup's ``settings.by_task.t`` become
  ``tasks.t.settings``, ``settings.procedures.p`` becomes ``procedures.p.settings``;
  the owner keeps its core settings;
- a file whose owners would then hold overlays while it defines more than one owner
  is split into one file per owner (``<file stem>.<owner name>.yaml`` beside it), and
  task or procedure definitions in a file with owners move to
  ``<file stem>.definitions.yaml``: in an owner's file they would read as overlays.

A block that cannot be converted without guessing (a task key with the name of a
core key, a block naming another task, a key set twice) is refused.
"""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from murineshiftwork.config.errors import ConfigError
from murineshiftwork.config.layered import OWNER_SECTIONS, RESERVED_TASK_KEYS
from murineshiftwork.config.loader import TREE_DIRS, tree_files
from murineshiftwork.config.strict_yaml import load_yaml, read_config_text


def _put(target: dict[str, Any], key: str, value: Any, where: str) -> None:
    if key in target:
        raise ConfigError(f"{where}: {key!r} would be set twice")
    target[key] = value


def _flatten(block: Any, task: str, where: str) -> dict[str, Any]:
    """A today-shape task-level block (core keys plus ``tasks.<task>``) as one flat
    block of the new shape."""
    if not isinstance(block, Mapping):
        raise ConfigError(f"{where}: expected a mapping")
    out: dict[str, Any] = {}
    for key, value in block.items():
        if key == "tasks":
            for name, own in (value or {}).items():
                if name != task:
                    raise ConfigError(
                        f"{where}.tasks.{name}: a block of task {task!r} names "
                        f"another task; it never applies"
                    )
                if not isinstance(own, Mapping):
                    raise ConfigError(f"{where}.tasks.{name}: expected a mapping")
                for own_key, own_value in own.items():
                    if own_key in RESERVED_TASK_KEYS:
                        raise ConfigError(
                            f"{where}.tasks.{name}.{own_key}: a task key with the "
                            "name of a core key cannot sit beside the core keys"
                        )
                    _put(out, own_key, own_value, where)
        elif key in ("procedures", "by_task"):
            raise ConfigError(f"{where}.{key}: not allowed in a task's block")
        else:
            _put(out, key, value, where)
    return out


def _split_owner(
    owner: Mapping[str, Any], where: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """An owner entry without its task and procedure settings, and those settings
    as overlay sections (``tasks``, ``procedures``)."""
    entry = {k: v for k, v in owner.items() if k != "settings"}
    settings = owner.get("settings")
    overlays: dict[str, Any] = {}
    if not settings:
        if settings is not None:
            entry["settings"] = settings
        return entry, overlays
    core: dict[str, Any] = {}
    tasks: dict[str, Any] = {}
    procedures: dict[str, Any] = {}
    for key, value in settings.items():
        if key in ("tasks", "by_task"):
            for t, block in (value or {}).items():
                target = tasks.setdefault(t, {}).setdefault("settings", {})
                for k, v in (block or {}).items():
                    if key == "tasks" and k in RESERVED_TASK_KEYS:
                        raise ConfigError(
                            f"{where}.settings.tasks.{t}.{k}: a task key with the "
                            "name of a core key cannot sit beside the core keys"
                        )
                    _put(target, k, v, f"{where}.settings.{key}.{t}")
        elif key == "procedures":
            for p, block in (value or {}).items():
                procedures[p] = {"settings": dict(block or {})}
        else:
            core[key] = value
    if core:
        entry["settings"] = core
    if tasks:
        overlays["tasks"] = tasks
    if procedures:
        overlays["procedures"] = procedures
    return entry, overlays


def _convert_tasks(body: Mapping[str, Any], label: str) -> dict[str, Any]:
    tasks: dict[str, Any] = {}
    for name, task in (body or {}).items():
        task = task or {}
        entry = {k: v for k, v in task.items() if k not in ("settings", "modes")}
        where = f"{label}: tasks.{name}"
        if task.get("settings"):
            entry["settings"] = _flatten(task["settings"], name, f"{where}.settings")
        if task.get("modes"):
            entry["modes"] = {
                m: _flatten(b or {}, name, f"{where}.modes.{m}")
                for m, b in task["modes"].items()
            }
        tasks[name] = entry
    return tasks


def convert_fragment(
    fragment: Mapping[str, Any], label: str = ""
) -> list[tuple[str | None, dict[str, Any]]]:
    """Return one today-shape fragment in the master-document shape.

    Returns ``(part, fragment)`` pairs: a single pair with ``part`` ``None`` when
    the file converts as it is; otherwise one per owner (``part`` the owner's name)
    and one for the definitions (``part`` ``"definitions"``), as the single-owner
    rule needs.

    Raises:
        ConfigError: for a block that cannot be converted without guessing.
    """
    head = {k: v for k, v in fragment.items() if k == "schema_version"}
    definitions: dict[str, Any] = {}
    owners: list[tuple[str, str, Any, dict[str, Any]]] = []
    for section, body in fragment.items():
        if section == "schema_version":
            continue
        if section == "tasks":
            definitions["tasks"] = _convert_tasks(body, label)
        elif section in OWNER_SECTIONS:
            for name, owner in (body or {}).items():
                entry, overlays = (
                    _split_owner(owner, f"{label}: {section}.{name}")
                    if isinstance(owner, Mapping)
                    else (owner, {})
                )
                owners.append((section, str(name), entry, overlays))
        else:
            definitions[section] = body
    with_overlays = any(overlays for *_, overlays in owners)
    if not owners or (not definitions and (len(owners) == 1 or not with_overlays)):
        out = {**head, **definitions}
        for section, name, entry, overlays in owners:
            out.setdefault(section, {})[name] = entry
            out.update(overlays)
        return [(None, out)]
    parts: list[tuple[str | None, dict[str, Any]]] = []
    if definitions:
        parts.append(("definitions", {**head, **definitions}))
    if with_overlays:
        for section, name, entry, overlays in owners:
            parts.append((name, {**head, section: {name: entry}, **overlays}))
    else:
        out = dict(head)
        for section, name, entry, _ in owners:
            out.setdefault(section, {})[name] = entry
        parts.append(("owners", out))
    return parts


@dataclass
class Conversion:
    """What :func:`convert_tree` did.

    Attributes:
        converted: files converted in place, relative to the destination.
        split: per source file split by the single-owner rule, the files written.
    """

    converted: list[str] = field(default_factory=list)
    split: dict[str, list[str]] = field(default_factory=dict)


def convert_tree(src: str | Path, dst: str | Path) -> Conversion:
    """Write ``src`` converted into ``dst``: every fragment converted (and split
    where the single-owner rule needs it), ``state/`` and every other file copied."""
    src, dst = Path(src), Path(dst)
    fragments = set(tree_files(src))
    done = Conversion()
    for path in sorted(p for p in src.rglob("*") if p.is_file()):
        rel = path.relative_to(src)
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if path not in fragments or rel.parts[0] not in TREE_DIRS:
            shutil.copyfile(path, target)
            continue
        if rel.parts[0] == "state":
            shutil.copyfile(path, target)
            done.converted.append(rel.as_posix())
            continue
        data = load_yaml(read_config_text(path), rel.as_posix()) or {}
        for part, body in convert_fragment(data, rel.as_posix()):
            out = (
                target if part is None else target.with_name(f"{path.stem}.{part}.yaml")
            )
            if part is not None and out.exists():
                raise ConfigError(f"{out}: exists; cannot split {rel} into it")
            out.write_text(
                yaml.safe_dump(body, sort_keys=False, allow_unicode=True, width=88),
                encoding="utf-8",
            )
            name = out.relative_to(dst).as_posix()
            if part is None:
                done.converted.append(name)
            else:
                done.split.setdefault(rel.as_posix(), []).append(name)
    return done


def main(argv: list[str] | None = None) -> None:
    """``python -m murineshiftwork.config.layered_convert SRC DST``."""
    import sys

    args = argv if argv is not None else sys.argv[1:]
    done = convert_tree(args[0], args[1])
    written = sum(len(v) for v in done.split.values())
    print(
        f"converted {len(done.converted)} files into {args[1]}; split "
        f"{len(done.split)} files into {written} by the single-owner rule"
    )


if __name__ == "__main__":
    main()
