"""Prototype: convert today's schema 3 fragments to the master-document shape of
:mod:`.layered`.

Each fragment is converted on its own, so a converted tree keeps its file layout
and its provenance labels:

- ``tasks.t.settings.tasks.t.X`` becomes ``tasks.t.settings.X`` (core keys stay);
- ``tasks.t.modes.m.tasks.t.X`` becomes ``tasks.t.modes.m.X``;
- an owner's ``settings.tasks.t`` becomes ``<owner>.tasks.t.settings`` and its
  ``settings.procedures.p`` becomes ``<owner>.procedures.p.settings``;
- a setup's ``settings.by_task.t.K`` becomes ``setups.S.tasks.t.settings.K``.

A task block that cannot be flattened (a task key with the name of a core key, a
block naming another task, a key set twice) is refused rather than guessed.
"""

from __future__ import annotations

import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from murineshiftwork.config.errors import ConfigError
from murineshiftwork.config.layered import CORE_KEYS
from murineshiftwork.config.loader import TREE_DIRS, tree_files
from murineshiftwork.config.strict_yaml import load_yaml, read_config_text

_OWNERS = ("machines", "setups", "subjects")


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
                    if own_key in CORE_KEYS or own_key in ("tasks", "procedures"):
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


def _split_owner(owner: Mapping[str, Any], where: str) -> dict[str, Any]:
    out = {k: v for k, v in owner.items() if k != "settings"}
    settings = owner.get("settings")
    if settings is None:
        return out
    core: dict[str, Any] = {}
    tasks: dict[str, Any] = {}
    procedures: dict[str, Any] = {}
    for key, value in settings.items():
        if key == "tasks":
            for t, block in (value or {}).items():
                tasks.setdefault(t, {}).setdefault("settings", {})
                for k, v in block.items():
                    _put(tasks[t]["settings"], k, v, f"{where}.settings.tasks.{t}")
        elif key == "procedures":
            for p, block in (value or {}).items():
                procedures[p] = {"settings": dict(block)}
        elif key == "by_task":
            for t, block in (value or {}).items():
                tasks.setdefault(t, {}).setdefault("settings", {})
                for k, v in block.items():
                    _put(tasks[t]["settings"], k, v, f"{where}.settings.by_task.{t}")
        else:
            core[key] = value
    for t, entry in tasks.items():
        bad = sorted(k for k in entry["settings"] if k in ("tasks", "procedures"))
        if bad:
            raise ConfigError(f"{where}.tasks.{t}: keys {bad} cannot be flattened")
    if core:
        out["settings"] = core
    if tasks:
        out["tasks"] = tasks
    if procedures:
        out["procedures"] = procedures
    return out


def convert_fragment(fragment: Mapping[str, Any], label: str = "") -> dict[str, Any]:
    """Return one today-shape fragment in the master-document shape.

    Raises:
        ConfigError: for a block that cannot be converted without guessing.
    """
    out: dict[str, Any] = {}
    for section, body in fragment.items():
        if section == "tasks":
            tasks: dict[str, Any] = {}
            for name, task in (body or {}).items():
                entry = {
                    k: v for k, v in task.items() if k not in ("settings", "modes")
                }
                where = f"{label}: tasks.{name}"
                if task.get("settings"):
                    entry["settings"] = _flatten(
                        task["settings"], name, f"{where}.settings"
                    )
                if task.get("modes"):
                    entry["modes"] = {
                        m: _flatten(b or {}, name, f"{where}.modes.{m}")
                        for m, b in task["modes"].items()
                    }
                tasks[name] = entry
            out[section] = tasks
        elif section in _OWNERS:
            out[section] = {
                name: _split_owner(owner, f"{label}: {section}.{name}")
                if isinstance(owner, Mapping)
                else owner
                for name, owner in (body or {}).items()
            }
        else:
            out[section] = body
    return out


def convert_tree(src: str | Path, dst: str | Path) -> list[str]:
    """Write ``src`` converted into ``dst``: every fragment converted, every other
    file copied. Returns the converted files' paths relative to ``dst``."""
    src, dst = Path(src), Path(dst)
    fragments = set(tree_files(src))
    converted: list[str] = []
    for path in sorted(p for p in src.rglob("*") if p.is_file()):
        rel = path.relative_to(src)
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if path in fragments and rel.parts[0] in TREE_DIRS:
            data = load_yaml(read_config_text(path), rel.as_posix()) or {}
            new = convert_fragment(data, rel.as_posix())
            target.write_text(
                yaml.safe_dump(new, sort_keys=False, allow_unicode=True, width=88),
                encoding="utf-8",
            )
            converted.append(rel.as_posix())
        else:
            shutil.copyfile(path, target)
    return converted


def main(argv: list[str] | None = None) -> None:
    """``python -m murineshiftwork.config.layered_convert SRC DST``."""
    import sys

    args = argv if argv is not None else sys.argv[1:]
    done = convert_tree(args[0], args[1])
    print(f"converted {len(done)} fragments into {args[1]}")


if __name__ == "__main__":
    main()
