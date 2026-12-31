"""Every settings key at every level, generated from the key catalogue.

For each key the catalogue lists, and each level of a session, a marker value is
written into a copy of the example tree (or the request, or the package defaults)
and the run is resolved:

- wins: the marker is the run's value when no higher level sets the key;
- loses: a higher level's marker beats it, and ``explain`` lists it as overridden;
- provenance: the winning level, file and line (found by an independent YAML parse);
- inherit and null: ``<inherit>`` gives the level below, ``null`` is a value;
- refused: at a level the key may not be set at, the tree does not load, and the
  issue names the file and line;
- hash: the payload hash changes with the value, and runs that do not involve the
  edited entity keep theirs.

A key added to a settings model is covered here without a new test.
"""

from __future__ import annotations

import copy
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_v3_support import (
    PACKAGE_DEFAULTS,
    PACKAGES,
    PS,
    S1,
    S2,
    TASK_VERSIONS,
    TREE,
    installed_rce_claim,  # noqa: F401 - autouse fixture
    request,
)

from murineshiftwork.config import ConfigError, load_config, resolve
from murineshiftwork.config.introspect import KeySpec, explain, key_catalogue, load_tree
from murineshiftwork.config.merge import INHERIT

# The run under test: every session level takes part.
SETUP, MACHINE, SUBJECT, TASK, MODE = "setup-c", "machine-b", S2, PS, "habituation"
SESSION_LEVELS = ("defaults", "machine", "setup", "task", "mode", "subject", "run")
FILE_LEVELS = {
    "machine": (f"machines/{MACHINE}.yaml", ("machines", MACHINE, "settings")),
    "setup": (f"setups/{SETUP}.yaml", ("setups", SETUP, "settings")),
    "task": (f"tasks/{TASK}.yaml", ("tasks", TASK, "settings")),
    "mode": (f"tasks/{TASK}.yaml", ("tasks", TASK, "modes", MODE)),
    "subject": (f"subjects/{SUBJECT}.yaml", ("subjects", SUBJECT, "settings")),
}
# A run that does not involve the entity edited at each level.
UNAFFECTED = {
    "machine": ("setup-a", S1, "task_a", None),
    "setup": ("setup-a", S1, "task_a", None),
    "task": ("setup-a", S1, "task_a", None),
    "mode": (SETUP, SUBJECT, TASK, None),
    "subject": ("setup-a", S1, "task_a", None),
}
SOUND_CUE = "matrix_cue"
TASK_KEY = ("tasks", TASK, "n_max_trials")


@dataclass(frozen=True)
class Key:
    path: tuple[str, ...]  # under settings
    spec: KeySpec

    @property
    def pointer(self) -> str:
        return "/settings/" + "/".join(self.path)

    @property
    def levels(self) -> tuple[str, ...]:
        return tuple(lv for lv in SESSION_LEVELS if lv in self.spec.levels)

    def marker(self, n: int) -> Any:
        """The ``n``-th of a set of distinct values of this key's type."""
        spec = self.spec
        if spec.enum:
            return spec.enum[n % len(spec.enum)]
        if spec.type == "boolean":
            return bool(n % 2)
        if spec.type == "integer":
            return 101 + n
        if spec.type == "number":
            return round(0.0101 + n / 1000, 4)
        if spec.type == "array":
            return [f"unit_{n}"]
        return f"marker-{n}"

    def distinct(self) -> int:
        if self.spec.enum:
            return len(self.spec.enum)
        return 2 if self.spec.type == "boolean" else 100


def _keys() -> list[Key]:
    out = []
    for spec in key_catalogue():
        if not spec.pointer.startswith("/settings/") or not spec.levels:
            continue
        path = tuple(spec.pointer.split("/")[2:])
        if path[0] in ("tasks", "procedures"):
            continue  # one object per task or procedure: TASK_KEY below
        if path[0] == "by_task":
            continue  # a setup's per-task block: test_config_by_task.py
        path = tuple(SOUND_CUE if p == "*" and path[0] == "sound" else p for p in path)
        path = tuple(
            "weigh_subject" if p == "*" and path[0] == "hooks" else p for p in path
        )
        out.append(Key(path, spec))
    tasks = next(s for s in key_catalogue() if s.pointer == "/settings/tasks/*")
    out.append(
        Key(
            TASK_KEY,
            KeySpec("/settings/tasks/*/n_max_trials", "integer", levels=tasks.levels),
        )
    )
    return out


KEYS = _keys()


# --- the edited tree ----------------------------------------------------------------


class Tree:
    """A copy of the example tree with markers written at levels."""

    def __init__(self, root: Path) -> None:
        self.root = root
        shutil.copytree(TREE, root)
        self.defaults = copy.deepcopy(PACKAGE_DEFAULTS[TASK])
        self.sets: list[str] = []
        self.overrides: dict[str, Any] = {}

    def _edit(self, level: str, fn: Any) -> None:
        name, where = FILE_LEVELS[level]
        path = self.root / name
        data = yaml.safe_load(path.read_text(encoding="utf-8").split("---\n", 1)[1])
        node = data
        for key in where:
            if not isinstance(node.get(key), dict):
                node[key] = {}
            node = node[key]
        fn(node)
        path.write_text(
            "---\n" + yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

    def clear(self, key: Key) -> None:
        """Remove the key from every level, so only the markers set it."""
        for level in FILE_LEVELS:
            self._edit(level, lambda node: _pop(node, key.path))
        _pop(self.defaults, key.path)

    def set(self, level: str, key: Key, value: Any) -> None:
        if level == "defaults":
            _put(self.defaults, key.path, value)
        elif level == "run":
            _put(self.overrides, key.path, value)
        else:
            self._edit(level, lambda node: _put(node, key.path, value))

    def line_of(self, level: str, key: Key) -> int:
        """1-based line of the key in its level's file, by PyYAML's own parse."""
        name, where = FILE_LEVELS[level]
        text = (self.root / name).read_text(encoding="utf-8")
        node = yaml.compose(text.split("---\n", 1)[1])
        offset = text[: text.index("---\n") + 4].count("\n")
        line = 0
        for part in (*where, *key.path):
            mark, node = next((k, v) for k, v in node.value if k.value == part)
            line = mark.start_mark.line
        return line + 1 + offset

    def resolve(self, setup=SETUP, subject=SUBJECT, task=TASK, mode=MODE):
        config = load_config(self.root)
        defaults = self.defaults if task == TASK else PACKAGE_DEFAULTS[task]
        return resolve(
            config,
            request(setup, subject, task, mode=mode, overrides=self.overrides or None),
            package_defaults=defaults,
            task_version=TASK_VERSIONS[task],
            package_versions=PACKAGES,
        ), config


def _put(node: dict, path: tuple[str, ...], value: Any) -> None:
    for key in path[:-1]:
        nxt = node.get(key)
        if not isinstance(nxt, dict):
            nxt = node[key] = {}
        node = nxt
    node[path[-1]] = value


def _pop(node: Any, path: tuple[str, ...]) -> None:
    for key in path[:-1]:
        if not isinstance(node, dict) or key not in node:
            return
        node = node[key]
    if isinstance(node, dict):
        node.pop(path[-1], None)


def _value(run: Any, key: Key) -> Any:
    node: Any = run.settings
    for part in key.path:
        if part not in node:
            return _ABSENT
        node = node[part]
    return _plain(node)


def _plain(value: Any) -> Any:
    if isinstance(value, dict) or hasattr(value, "items"):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


_ABSENT = object()


def _cases(kind: str) -> Iterator[Any]:
    for key in KEYS:
        levels = key.levels
        if kind == "single":
            for level in levels:
                yield pytest.param(key, level, id=f"{key.pointer}@{level}")
        elif kind == "pair":
            for i, low in enumerate(levels):
                for high in levels[i + 1 :]:
                    yield pytest.param(key, low, high, id=f"{key.pointer}@{low}<{high}")
        elif kind == "refused":
            for level in FILE_LEVELS:
                if level not in key.spec.levels:
                    yield pytest.param(key, level, id=f"{key.pointer}@{level}")


# --- checks -------------------------------------------------------------------------


@pytest.mark.parametrize(("key", "level"), list(_cases("single")))
def test_a_level_alone_sets_the_value(tmp_path, key, level):
    tree = Tree(tmp_path / "cfg")
    tree.clear(key)
    marker = key.marker(1)
    tree.set(level, key, marker)
    (run, _), config = tree.resolve()
    assert _value(run, key) == _plain(marker)
    assert run.provenance[key.pointer].level == level
    if level in FILE_LEVELS:
        [trace] = explain(
            config,
            request(SETUP, SUBJECT, TASK, mode=MODE),
            key.pointer,
            package_defaults=tree.defaults,
            task_version=TASK_VERSIONS[TASK],
            package_versions=PACKAGES,
        )
        assert trace.winner.file == FILE_LEVELS[level][0]
        assert trace.winner.line == tree.line_of(level, key)


@pytest.mark.parametrize(("key", "low", "high"), list(_cases("pair")))
def test_a_higher_level_wins(tmp_path, key, low, high):
    if key.distinct() < 2:
        pytest.skip("one value only")
    tree = Tree(tmp_path / "cfg")
    tree.clear(key)
    tree.set(low, key, key.marker(0))
    tree.set(high, key, key.marker(1))
    (run, provenance), _ = tree.resolve()
    assert _value(run, key) == _plain(key.marker(1))
    origin = provenance[key.pointer]
    assert origin.origin.level == high
    assert low in [o.level for o in origin.overrode]


@pytest.mark.parametrize(("key", "low", "high"), list(_cases("pair")))
def test_inherit_gives_the_level_below_and_null_is_a_value(tmp_path, key, low, high):
    tree = Tree(tmp_path / "cfg")
    tree.clear(key)
    tree.set(low, key, key.marker(0))
    tree.set(high, key, INHERIT)
    (run, _), _ = tree.resolve()
    assert _value(run, key) == _plain(key.marker(0))
    tree.set(high, key, None)
    try:
        (run, _), _ = tree.resolve()
    except ConfigError:
        return  # a model that refuses null for this key: refused, never ignored
    assert _value(run, key) is None


@pytest.mark.parametrize(("key", "level"), list(_cases("refused")))
def test_a_level_that_may_not_set_the_key_is_refused(tmp_path, key, level):
    tree = Tree(tmp_path / "cfg")
    tree.set(level, key, key.marker(1))
    loaded, issues = load_tree(tree.root)
    assert loaded is None
    [issue] = [i for i in issues if i.code == "level-not-allowed"]
    assert issue.file == FILE_LEVELS[level][0]
    assert issue.line == tree.line_of(level, key)
    where = f"(in {issue.file}:{issue.line})"
    with pytest.raises(ConfigError) as refused:
        load_config(tree.root)
    assert where in str(refused.value)


@pytest.mark.parametrize(("key", "level"), list(_cases("single")))
def test_the_hash_follows_the_value_and_spares_other_runs(tmp_path, key, level):
    if key.distinct() < 2:
        pytest.skip("one value only")
    tree = Tree(tmp_path / "cfg")
    tree.clear(key)
    tree.set(level, key, key.marker(0))
    (first, _), _ = tree.resolve()
    other = UNAFFECTED.get(level)
    before = tree.resolve(*other)[0].run.payload_sha256 if other else None
    tree.set(level, key, key.marker(1))
    (second, _), _ = tree.resolve()
    assert first.payload_sha256 != second.payload_sha256
    if other:
        assert tree.resolve(*other)[0].run.payload_sha256 == before
