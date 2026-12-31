"""The namespace a run uses: which spec names its folders and its subjects.

A config names the namespace of a run at the machine or the setup level
(``machines.<m>.namespace``, ``setups.<s>.namespace``; the setup's wins). The value
is a *reference*, one string:

- a built-in name, ``msw`` or ``msw@<version>``: the spec this package ships
  (:data:`BUILTIN`). A version that is not the shipped one is refused, so a config
  that pins one cannot silently run under another;
- or a spec file (``.yaml``, ``.yml`` or ``.json``), relative to the file that
  names it, read like a device's file reference.

A string and not inline content: a later ``-f`` file or request fragment replaces
it whole, as one value, so the override report names it and no spec is ever
assembled key by key from two files. The content still travels: the resolved run
carries the spec it used (:meth:`Namespace.record` plus ``content``).

A :class:`Namespace` is one parsed and checked spec. Everything that depends on the
namespace takes one explicitly: subject key and field checks, the folder name a
subject's fields build (``subject_dir``), splitting a folder name back
(``split_subject_dir``) and the session paths. Callers that have no run (readers,
legacy helpers) use :func:`builtin_namespace`.

**The subject folder rule.** A spec may hold a ``subject_dir`` block: ``id_field``
(the template field the config's subject key fills; not ``key``, which the config's
secret check refuses in a referenced file), ``template``, ``regex`` (splits a
folder name, for migration) and ``optional_fields``. The template's other fields
are the identity fields a subject carries, each checked with the spec's validator
of the same name. Without the block the folder name is the key and a subject
carries no identity fields the namespace checks.
"""

from __future__ import annotations

import re
import string
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any, Final

BUILTIN: Final[dict[str, Path]] = {
    "msw": Path(__file__).parent / "namespace.msw.yaml",
}
"""Built-in namespaces by name: the specs this package ships."""

_BUILTIN_REF = re.compile(r"(?P<name>[a-z][a-z0-9_-]*)(?:@(?P<version>[0-9][0-9.]*))?")
_FILE_SUFFIXES = (".yaml", ".yml", ".json")
_REQUIRED_LEVELS = ("subject", "session", "acquisition")


class NamespaceError(ValueError):
    """A namespace reference or spec that cannot be used (one line)."""


def is_file_reference(ref: str) -> bool:
    """Whether a namespace reference names a spec file rather than a built-in."""
    return PurePosixPath(ref).suffix.lower() in _FILE_SUFFIXES


@dataclass(frozen=True)
class Namespace:
    """One checked namespace spec.

    Attributes:
        name: the spec's ``name``, else the built-in name or the file's stem.
        version: the spec's ``version``.
        source: where it was read: ``builtin:<name>``, ``bundle:<name>`` (a spec a
            run carried that this package does not ship) or the file as recorded.
        sha256: sha256 of the spec's canonical JSON (RFC 8785).
        content: the spec as JSON data.
        key: the template field the subject key fills (``""`` without a rule).
        fields: the other fields of the subject folder rule, in template order, to
            whether each is required.
        patterns: field (the key's included) to its validator pattern, if any.
    """

    name: str
    version: str
    source: str
    sha256: str
    content: Mapping[str, Any] = field(repr=False)
    key: str = ""
    fields: Mapping[str, bool] = field(default_factory=dict)
    patterns: Mapping[str, str] = field(default_factory=dict, repr=False)
    builder: Any = field(default=None, repr=False, compare=False)
    _subject_builder: Any = field(default=None, repr=False, compare=False)
    _regex: re.Pattern | None = field(default=None, repr=False, compare=False)

    @property
    def label(self) -> str:
        """``name@version``, how messages name the namespace."""
        return f"{self.name}@{self.version}"

    def record(self) -> dict[str, str]:
        """What a run records: name, version, source and sha256."""
        return {
            "name": self.name,
            "version": self.version,
            "source": self.source,
            "sha256": self.sha256,
        }

    @classmethod
    def from_content(
        cls, content: Any, *, source: str, name: str | None = None
    ) -> Namespace:
        """Check and parse a spec.

        Raises:
            NamespaceError: not a mapping, no version, a level a session needs is
                missing, the builder refuses it, or its ``subject_dir`` block is
                malformed; one line naming ``source``.
        """
        from acquisition_namespace import NamespaceBuilder

        from murineshiftwork.config.canonical import sha256_hex
        from murineshiftwork.config.merge import to_jsonable

        def refuse(reason: str) -> NamespaceError:
            return NamespaceError(f"namespace {source}: {reason}")

        if not isinstance(content, Mapping):
            raise refuse(f"a spec is a mapping, found {type(content).__name__}")
        data = to_jsonable(dict(content))
        version = data.get("version")
        if not isinstance(version, str) or not version:
            raise refuse("no version (a quoted string such as '1.0')")
        missing = [
            lv for lv in _REQUIRED_LEVELS if lv not in (data.get("levels") or {})
        ]
        if missing:
            raise refuse(f"no levels {missing}; a session path needs them")
        spec = {k: v for k, v in data.items() if k not in ("name", "subject_dir")}
        try:
            builder = NamespaceBuilder.from_dict(spec)
        except Exception as exc:  # the builder's own errors vary by type
            raise refuse(str(exc).splitlines()[0] if str(exc) else repr(exc)) from None
        spec_name = data.get("name", name)
        if not isinstance(spec_name, str) or not spec_name:
            raise refuse("no name")
        validators = data.get("validators") or {}
        if not isinstance(validators, Mapping):
            raise refuse("validators is not a mapping")
        patterns_all = {
            n: str(v["pattern"])
            for n, v in validators.items()
            if isinstance(v, Mapping) and "pattern" in v
        }
        base = {
            "name": spec_name,
            "version": version,
            "source": source,
            "sha256": sha256_hex(data),
            "content": data,
            "builder": builder,
        }
        block = data.get("subject_dir")
        if block is None:
            return cls(**base)
        if not isinstance(block, Mapping):
            raise refuse("subject_dir is not a mapping")
        key, template = block.get("id_field"), block.get("template")
        if not isinstance(key, str) or not isinstance(template, str):
            raise refuse("subject_dir needs id_field and template")
        try:
            names = [f[1] for f in string.Formatter().parse(template) if f[1]]
        except ValueError as exc:
            raise refuse(f"subject_dir.template: {exc}") from None
        optional = block.get("optional_fields") or []
        if key not in names:
            raise refuse(f"subject_dir.id_field {key!r} is not a template field")
        if key in optional or not set(optional) <= set(names):
            raise refuse(
                "subject_dir.optional_fields must be template fields other than the key"
            )
        literal = "".join(f[0] for f in string.Formatter().parse(template))
        if any(c in literal for c in "/\\:") or ".." in literal:
            raise refuse(
                "subject_dir.template: its text must build one folder name "
                "(no '/', '\\', ':' or '..')"
            )
        regex = block.get("regex")
        try:
            compiled = re.compile(regex) if regex else None
            subject_builder = NamespaceBuilder.from_dict(
                {
                    "version": version,
                    "hierarchy": ["subject_dir"],
                    "levels": {
                        "subject_dir": {
                            k: block[k]
                            for k in ("template", "regex", "optional_fields")
                            if k in block
                        }
                    },
                }
            )
        except Exception as exc:
            raise refuse(f"subject_dir: {str(exc).splitlines()[0]}") from None
        return cls(
            **base,
            key=key,
            fields={n: n not in optional for n in names if n != key},
            patterns={n: patterns_all[n] for n in names if n in patterns_all},
            _subject_builder=subject_builder,
            _regex=compiled,
        )

    # --- subjects -----------------------------------------------------------------

    def _check_field(self, name: str, value: Any) -> None:
        from murineshiftwork.namespace.paths import _validate_path_component

        if not isinstance(value, str):
            raise ValueError(
                f"{name} {value!r} is not a string; quote it (namespace {self.label})"
            )
        pattern = self.patterns.get(name)
        if pattern is not None and not re.fullmatch(pattern, value):
            raise ValueError(
                f"{name} {value!r} does not match {pattern} (namespace {self.label})"
            )
        if "/" in value or value in ("", ".", ".."):
            raise ValueError(f"{name} {value!r} is not a folder name component")
        _validate_path_component(value, name)

    def check_subject_id(self, key: str) -> str:
        """Return ``key`` when this namespace accepts it as a subject key.

        Raises:
            ValueError: no match for the key field's pattern, or not a safe path
                component.
        """
        self._check_field(self.key or "subject key", key)
        return key

    def subject_dir(self, key: str, fields: Mapping[str, Any]) -> str:
        """The folder name of a subject: built from its key and identity fields.

        ``fields`` may hold more than the rule uses (a subject's whole identity).
        An absent optional field is dropped with its ``_``; without a rule the
        folder name is the key.

        Raises:
            ValueError: the key or a field is not a string, does not match its
                pattern, or a required field is missing; names the field and the
                namespace. The built name is not one folder name.
        """
        from murineshiftwork.namespace.paths import check_folder_name

        self.check_subject_id(key)
        if self._subject_builder is None:
            return key
        values = {self.key: key}
        for name, required in self.fields.items():
            value = fields.get(name)
            if value is None:
                if required:
                    raise ValueError(f"{name} is required by namespace {self.label}")
                continue
            self._check_field(name, value)
            values[name] = value
        built = self._subject_builder.build_path("subject_dir", values)
        return check_folder_name(built, f"subject folder of namespace {self.label}")

    def split_subject_dir(self, name: str) -> tuple[str, dict[str, str]]:
        """Split a folder name into the subject key and its identity fields; they
        must build ``name`` back. Without a rule the key is the name.

        Raises:
            ValueError: the name does not match the rule, or does not build back.
        """
        if self._subject_builder is None or self._regex is None:
            self.check_subject_id(name)
            return name, {}
        match = self._regex.fullmatch(name)
        if match is None:
            template = self._subject_builder.spec.levels["subject_dir"].template
            raise ValueError(
                f"{name!r} does not split by the subject_dir rule of namespace "
                f"{self.label} ({template})"
            )
        groups = {k: v for k, v in match.groupdict().items() if v is not None}
        key = groups.pop(self.key)
        built = self.subject_dir(key, groups)
        if built != name:
            raise ValueError(
                f"{name!r}: the subject_dir rule of namespace {self.label} builds "
                f"{built!r} from its fields"
            )
        return key, groups

    def subject_ids(self, key: str, fields: Mapping[str, Any]) -> dict[str, str]:
        """The key and the rule's fields a subject carries, named as this namespace
        names them (what a session records)."""
        ids = {self.key or "subject": key}
        for name in self.fields:
            value = fields.get(name)
            if value is not None:
                ids[name] = str(value)
        return ids


@cache
def _builtin(name: str) -> Namespace:
    import yaml

    path = BUILTIN[name]
    content = yaml.safe_load(path.read_text(encoding="utf-8"))
    return Namespace.from_content(content, source=f"builtin:{name}", name=name)


def builtin_namespace(ref: str = "msw") -> Namespace:
    """A built-in namespace by reference: ``name`` or ``name@version``.

    Raises:
        NamespaceError: an unknown name, or a version this package does not ship.
    """
    match = _BUILTIN_REF.fullmatch(ref)
    if match is None or match["name"] not in BUILTIN:
        raise NamespaceError(
            f"namespace {ref!r}: not a built-in (built-in: {sorted(BUILTIN)}) and "
            f"not a spec file ({', '.join(_FILE_SUFFIXES)})"
        )
    found = _builtin(match["name"])
    if match["version"] is not None and match["version"] != found.version:
        raise NamespaceError(f"namespace {ref!r}: this msw ships {found.label}")
    return found


def carried_namespace(ref: str, content: Any) -> Namespace:
    """The namespace a built-in reference names when a run carries its spec (a
    bundle's ``namespace`` part).

    The bundle's own sha256 only proves the part is intact, not where it came from,
    so the spec is checked against what this package ships:

    - this package ships the same name and version: the content must hash the same,
      and the shipped spec is used (source ``builtin:<name>``);
    - it does not (another version, or a name it does not know): the carried spec
      is used and recorded with source ``bundle:<name>``, never as a built-in.

    Raises:
        NamespaceError: the content differs from the shipped spec of the same
            name and version, its version differs from the one the reference
            pins, or it is malformed.
    """
    match = _BUILTIN_REF.fullmatch(ref)
    name = match["name"] if match else ref
    carried = Namespace.from_content(content, source=f"bundle:{name}", name=name)
    if match and match["version"] is not None and match["version"] != carried.version:
        raise NamespaceError(
            f"namespace {ref!r}: the carried spec is version {carried.version}"
        )
    if name in BUILTIN:
        shipped = _builtin(name)
        if shipped.version == carried.version:
            if shipped.sha256 != carried.sha256:
                raise NamespaceError(
                    f"namespace {ref!r}: the carried spec differs from the "
                    f"{shipped.label} this msw ships (sha256 {carried.sha256[:12]}, "
                    f"shipped {shipped.sha256[:12]})"
                )
            return shipped
    return carried


def load_namespace(
    ref: str,
    *,
    read: Callable[[str], Any] | None = None,
    recorded: str | None = None,
    builtins: Mapping[str, Any] | None = None,
) -> Namespace:
    """The namespace a reference names.

    Args:
        ref: a built-in name or a spec file reference.
        read: reads a spec file reference (parsed content); required for one.
        recorded: the file as a run records it (default: ``ref``).
        builtins: built-in reference to spec content carried with a run (a
            bundle); see :func:`carried_namespace`.

    Raises:
        NamespaceError: see :func:`builtin_namespace` and
            :meth:`Namespace.from_content`; a file reference with no reader.
    """
    if not is_file_reference(ref):
        if builtins and ref in builtins:
            return carried_namespace(ref, builtins[ref])
        return builtin_namespace(ref)
    if read is None:
        raise NamespaceError(f"namespace {ref!r}: no reader for spec files here")
    where = recorded or ref
    try:
        content = read(ref)
    except NamespaceError:
        raise
    except Exception as exc:
        raise NamespaceError(f"namespace {where}: {exc}") from None
    return Namespace.from_content(
        content, source=where, name=PurePosixPath(ref).stem.removeprefix("namespace.")
    )


__all__ = [
    "BUILTIN",
    "Namespace",
    "NamespaceError",
    "builtin_namespace",
    "carried_namespace",
    "is_file_reference",
    "load_namespace",
]
