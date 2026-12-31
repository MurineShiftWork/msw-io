"""Strict YAML for config files: one reading of every scalar, or a refusal.

PyYAML implements YAML 1.1, where ``on``, ``no`` and ``yes`` are booleans, ``0755`` is
an octal number, ``12:30`` is the base-60 number 750 and ``2026-11-10`` is a date. YAML
1.2 reads all of these differently. A config file is edited by people and read by
several tools, so a scalar whose meaning depends on the reader is refused, with the
file, line and column, instead of being read one way silently.

What the loader reads, for plain (unquoted) scalars:

- ``null``, ``~`` and an empty value: ``None``.
- ``true`` and ``false`` (any capitalisation YAML 1.2 allows): booleans.
- Decimal integers without leading zeros, and decimal floats with a dot and an
  optional signed exponent (``0.1``, ``1.5e-3``): numbers.
- Everything else: a string, as written. Dates and times stay strings.

What it refuses:

- the YAML 1.1 booleans ``yes``/``no``/``on``/``off``, as keys and as values;
- octal (``0755``), binary, hexadecimal, base-60 (``12:30``) and underscored
  (``1_000``) numbers, and exponents without a dot or sign (``1e3``);
- ``.nan`` and ``.inf``, and floats too large to be finite;
- duplicate keys in one mapping, and keys that collide once written as strings
  (``1`` and ``"1"``); keys other than strings and integers;
- every tag (``!!binary``, ``!!python/...``, ``!custom``), and the YAML 1.1 merge
  key ``<<``.

Quoting a value always makes it a string, so a refused scalar is fixed by quoting it
or by writing it in the one spelling above.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, Node, ScalarNode

from murineshiftwork.config.errors import ConfigSyntaxError

_NULL = "tag:yaml.org,2002:null"
_BOOL = "tag:yaml.org,2002:bool"
_INT = "tag:yaml.org,2002:int"
_FLOAT = "tag:yaml.org,2002:float"
_AMBIGUOUS = "tag:murineshiftwork,2026:ambiguous"
_DIGITS_AND_SIGNS = list("-+0123456789")


class StrictLoader(yaml.SafeLoader):
    """A ``SafeLoader`` restricted to scalars that YAML 1.1 and 1.2 read alike."""

    yaml_implicit_resolvers: dict[Any, list[tuple[str, re.Pattern[str]]]] = {}
    yaml_constructors = dict(yaml.SafeLoader.yaml_constructors)

    def compose_node(self, parent: Node | None, index: Any) -> Node | None:
        """Refuse explicit tags before the node is built."""
        event = self.peek_event()  # type: ignore[no-untyped-call]
        tag = getattr(event, "tag", None)
        if tag is not None:
            raise ConstructorError(
                None,
                None,
                f"tag {tag!r} is not allowed in a config file",
                event.start_mark,
            )
        return super().compose_node(parent, index)

    def construct_mapping(
        self, node: MappingNode, deep: bool = False
    ) -> dict[Any, Any]:
        """Build a mapping, refusing duplicate, colliding and non-string keys."""
        if not isinstance(node, MappingNode):
            raise ConstructorError(
                None, None, f"expected a mapping, found {node.id}", node.start_mark
            )
        mapping: dict[Any, Any] = {}
        seen: dict[str, Any] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if isinstance(key, bool) or not isinstance(key, str | int):
                raise ConstructorError(
                    "while reading a mapping",
                    node.start_mark,
                    f"keys must be strings or integers, found {key!r}",
                    key_node.start_mark,
                )
            spelled = str(key)
            if spelled in seen:
                first = seen[spelled]
                problem = (
                    f"duplicate key {key!r}"
                    if first == key
                    else f"keys {first!r} and {key!r} collide as strings"
                )
                raise ConstructorError(
                    "while reading a mapping",
                    node.start_mark,
                    problem,
                    key_node.start_mark,
                )
            seen[spelled] = key
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def _construct_int(loader: StrictLoader, node: ScalarNode) -> int:
    return int(loader.construct_scalar(node))


def _construct_float(loader: StrictLoader, node: ScalarNode) -> float:
    value = float(loader.construct_scalar(node))
    if not math.isfinite(value):
        raise ConstructorError(
            None, None, f"number {node.value!r} is not finite", node.start_mark
        )
    return value


def _refuse_ambiguous(loader: StrictLoader, node: ScalarNode) -> Any:
    raise ConstructorError(
        None,
        None,
        f"plain value {node.value!r} reads differently in YAML 1.1 and 1.2; quote "
        "it for a string, or write true/false, a decimal integer, or a decimal "
        "number with a dot",
        node.start_mark,
    )


def _resolver(tag: str, pattern: str, first: list[str] | None) -> None:
    StrictLoader.add_implicit_resolver(tag, re.compile(pattern, re.X), first)


# Order matters: for a given first character the first matching pattern wins.
_resolver(_NULL, r"^(?:~|null|Null|NULL|)$", ["~", "n", "N", ""])
_resolver(_BOOL, r"^(?:true|True|TRUE|false|False|FALSE)$", list("tTfF"))
_resolver(
    _AMBIGUOUS, r"^(?:yes|Yes|YES|no|No|NO|on|On|ON|off|Off|OFF)$", list("yYnNoO")
)
_resolver(_INT, r"^[-+]?(?:0|[1-9][0-9]*)$", _DIGITS_AND_SIGNS)
_resolver(
    _FLOAT,
    r"^[-+]?(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+][0-9]+)?$",
    [*_DIGITS_AND_SIGNS, "."],
)
_resolver(
    _AMBIGUOUS,
    r"""^[-+]?(?:
        0[0-9_]+                                # leading zero: octal in YAML 1.1
        |0[bB][01_]+|0[oO][0-7_]+|0[xX][0-9a-fA-F_]+
        |[0-9][0-9_]*(?::[0-5]?[0-9])+(?:\.[0-9_]*)?   # base 60
        |(?=[0-9._]*_)[0-9._]+(?:[eE][-+]?[0-9]+)?     # underscores
        |(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)[eE][-+]?[0-9]+  # exponent forms
        |\.(?:inf|Inf|INF)
    )$|^\.(?:nan|NaN|NAN)$""",
    [*_DIGITS_AND_SIGNS, "."],
)
_resolver(_AMBIGUOUS, r"^<<$", ["<"])

StrictLoader.add_constructor(_INT, _construct_int)
StrictLoader.add_constructor(_FLOAT, _construct_float)
StrictLoader.add_constructor(_AMBIGUOUS, _refuse_ambiguous)


def load_yaml(text: str, label: str) -> Any:
    """Parse one YAML document strictly.

    Args:
        text: the document.
        label: name of the source in error messages (a file label).

    Returns:
        The parsed value; ``None`` for an empty document.

    Raises:
        ConfigSyntaxError: for a YAML error or any refused construct, naming
            ``label``, the line and the column.
    """
    loader = StrictLoader(text)
    loader.name = label
    try:
        return loader.get_single_data()
    except yaml.YAMLError as exc:
        raise ConfigSyntaxError(f"{label}: {exc}") from exc
    finally:
        loader.dispose()


def load_yaml_lines(text: str, label: str) -> tuple[Any, dict[tuple[str, ...], int]]:
    """Parse one YAML document strictly and return it with the line of every key.

    The line map has the key path of every mapping key (keys written as strings,
    as the merge spells them) to its 1-based line, so provenance can say where in
    a file a value was written. List items have no line of their own; the line of
    the key holding the list stands for them.

    Raises:
        ConfigSyntaxError: as :func:`load_yaml`.
    """
    loader = StrictLoader(text)
    loader.name = label
    try:
        node = loader.get_single_node()
        if node is None:
            return None, {}
        data = loader.construct_document(node)
    except yaml.YAMLError as exc:
        raise ConfigSyntaxError(f"{label}: {exc}") from exc
    finally:
        loader.dispose()
    lines: dict[tuple[str, ...], int] = {}

    def walk(node: Node, path: tuple[str, ...]) -> None:
        if isinstance(node, MappingNode):
            for key_node, value_node in node.value:
                key = (*path, str(key_node.value))
                lines[key] = key_node.start_mark.line + 1
                walk(value_node, key)

    walk(node, ())
    return data, lines


def _encoding_hint(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in data[:64]:
        return "looks like UTF-16; save it as UTF-8"
    return "save it as UTF-8"


def read_config_text(path: str | Path, label: str | None = None) -> str:
    """Return the text of a config file, which must be UTF-8 (a BOM is dropped).

    Raises:
        ConfigSyntaxError: when the file is not UTF-8, naming the file and, for a
            UTF-16 file (as PowerShell 5 writes with ``>``), saying so.
    """
    path = Path(path)
    data = path.read_bytes()
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in data:
        # UTF-16 ASCII would decode as UTF-8 full of NULs
        raise ConfigSyntaxError(f"{label or path}: not UTF-8; {_encoding_hint(data)}")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConfigSyntaxError(
            f"{label or path}: not UTF-8 (byte {exc.start}); {_encoding_hint(data)}"
        ) from None
