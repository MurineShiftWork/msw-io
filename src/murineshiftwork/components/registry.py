"""Which model a file is: the ``model`` and ``schema_version`` declaration and its registry.

Every file msw writes declares the model it follows and that model's schema version:

```yaml
model: msw.session
schema_version: "2.1"
```

``schema_version`` is ``"<major>.<minor>"``. A minor version only adds optional fields,
so one class reads every minor of its major; a new major changes or removes fields and
is a new class (its older majors keep their classes, which are the readers of old
files). The registry maps ``(model, major)`` to that class, so a reader picks the model
from the file itself instead of guessing from file names.

A model class declares both fields with defaults, ``model`` as a single ``Literal``:

```python
@register
class Session(VersionedModel):
    model: Literal["msw.session"] = "msw.session"
    schema_version: str = "2.1"
```

:func:`register` refuses a class that does not. Modules that register models are
listed in :data:`BUILTIN_MODULES` and imported on the first lookup, so a reader finds
every model without importing them itself.
"""

from __future__ import annotations

import importlib
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal, Self, TypeVar, get_args, get_origin

from pydantic import BaseModel, model_validator

from murineshiftwork.components.base import KEEP_UNKNOWN, Component

BUILTIN_MODULES: Final[tuple[str, ...]] = (
    "murineshiftwork.config.run",
    "murineshiftwork.session_model",
)
"""Modules that register models on import; imported on the first lookup.

A module that defines registered models adds itself here, so a reader that only imports
the registry still finds its models."""

MODEL_NAME: Final = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
"""Model names are dotted lower-case words, such as ``msw.session``."""

_VERSION: Final = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")

M = TypeVar("M", bound=type[BaseModel])


class RegistryError(LookupError):
    """A model is not registered, or a file declares no model."""


class RegistrationError(TypeError):
    """A class cannot be registered: a declaration is missing or taken."""


@dataclass(frozen=True, order=True)
class SchemaVersion:
    """A parsed ``"<major>.<minor>"`` schema version."""

    major: int
    minor: int

    @classmethod
    def parse(cls, value: object) -> SchemaVersion:
        """Parse ``"<major>.<minor>"``, or a bare integer major as older files write.

        Raises:
            ValueError: for anything else.
        """
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return cls(value, 0)
        if isinstance(value, str):
            match = _VERSION.match(value)
            if match:
                return cls(int(match[1]), int(match[2]))
        raise ValueError(f"schema_version must be '<major>.<minor>', got {value!r}")

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}"


class VersionedModel(Component):
    """Base of a file-level model: declares ``model`` and ``schema_version``.

    A subclass sets both defaults (see the module docstring). Validation refuses a
    file that names another model or another major version; any minor version of the
    major is read.
    """

    model: str
    schema_version: str

    @model_validator(mode="after")
    def _check_declaration(self) -> Self:
        own_model, own_version = declaration_of(type(self))
        if self.model != own_model:
            raise ValueError(f"model is {self.model!r}, expected {own_model!r}")
        version = SchemaVersion.parse(self.schema_version)
        if version.major != own_version.major:
            raise ValueError(
                f"{own_model} schema_version {self.schema_version} is not major "
                f"{own_version.major}"
            )
        return self


def declaration_of(cls: type[BaseModel]) -> tuple[str, SchemaVersion]:
    """Return the ``(model, schema_version)`` a model class declares.

    Raises:
        RegistrationError: if the class lacks either field, a default for it, or
            declares ``model`` as anything but a ``Literal`` of its default.
    """
    fields = cls.model_fields
    for name in ("model", "schema_version"):
        if name not in fields or fields[name].is_required():
            raise RegistrationError(f"{cls.__name__} declares no default {name!r}")
    model = fields["model"].default
    annotation = fields["model"].annotation
    if get_origin(annotation) is not Literal or get_args(annotation) != (model,):
        raise RegistrationError(
            f"{cls.__name__}.model must be Literal[{model!r}], got {annotation!r}"
        )
    if not isinstance(model, str) or not MODEL_NAME.match(model):
        raise RegistrationError(f"{cls.__name__}: bad model name {model!r}")
    try:
        version = SchemaVersion.parse(fields["schema_version"].default)
    except ValueError as exc:
        raise RegistrationError(f"{cls.__name__}: {exc}") from exc
    return model, version


@dataclass(frozen=True)
class RegisteredModel:
    """One registry entry: a model name, its schema version and the class."""

    model: str
    version: SchemaVersion
    cls: type[BaseModel]

    @property
    def schema_id(self) -> str:
        """The JSON Schema ``$id``: ``msw/<model>/<major>.<minor>``."""
        return f"msw/{self.model}/{self.version}"

    def json_schema(self) -> dict[str, Any]:
        """Return the class's JSON Schema with its ``$id``."""
        return {"$id": self.schema_id, **self.cls.model_json_schema()}


class ModelRegistry:
    """Map ``(model, major version)`` to the class that reads that model."""

    def __init__(self, builtin_modules: tuple[str, ...] = ()) -> None:
        self._entries: dict[tuple[str, int], RegisteredModel] = {}
        self._builtin_modules = builtin_modules
        self._loaded = False

    def register(self, cls: M) -> M:
        """Register a model class; usable as a class decorator.

        Raises:
            RegistrationError: if the class's declaration is missing or invalid, or
                another class is registered for the same model and major.
        """
        model, version = declaration_of(cls)
        key = (model, version.major)
        known = self._entries.get(key)
        if known is not None and known.cls is not cls:
            raise RegistrationError(
                f"{model} {version.major}.x is already {known.cls.__qualname__}"
            )
        self._entries[key] = RegisteredModel(model, version, cls)
        return cls

    def _load_builtins(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        for module in self._builtin_modules:
            importlib.import_module(module)

    def entry(self, model: str, schema_version: object) -> RegisteredModel:
        """Return the entry for a model and any schema version of its major.

        Raises:
            RegistryError: if no class reads that model at that major version.
            ValueError: if ``schema_version`` does not parse.
        """
        self._load_builtins()
        version = SchemaVersion.parse(schema_version)
        found = self._entries.get((model, version.major))
        if found is None:
            majors = sorted(m for (name, m) in self._entries if name == model)
            known = f"; registered majors: {majors}" if majors else ""
            raise RegistryError(f"no model {model!r} {version}{known}")
        return found

    def lookup(self, model: str, schema_version: object) -> type[BaseModel]:
        """Return the class that reads ``model`` at ``schema_version``."""
        return self.entry(model, schema_version).cls

    def load(self, data: Mapping[str, Any], *, keep_unknown: bool = True) -> BaseModel:
        """Validate file data with the class its declaration names.

        Unknown keys are kept by default, so a file of a newer minor version reads
        without loss.

        Raises:
            RegistryError: if the data declares no model or an unregistered one.
        """
        declared = read_declaration(data)
        if declared is None:
            raise RegistryError("data declares no 'model' and 'schema_version'")
        cls = self.lookup(*declared)
        return cls.model_validate(data, context={KEEP_UNKNOWN: keep_unknown})

    def __iter__(self) -> Iterator[RegisteredModel]:
        self._load_builtins()
        return iter(sorted(self._entries.values(), key=lambda e: (e.model, e.version)))

    def __len__(self) -> int:
        self._load_builtins()
        return len(self._entries)


def read_declaration(data: Mapping[str, Any]) -> tuple[str, str] | None:
    """Return a file's ``(model, schema_version)``, or ``None`` if it declares none.

    Raises:
        ValueError: if only one of the two is present, or either has the wrong type.
    """
    model = data.get("model")
    version = data.get("schema_version")
    if model is None and version is None:
        return None
    if not isinstance(model, str) or version is None:
        raise ValueError(
            f"a declaration needs both 'model' and 'schema_version', got "
            f"model={model!r}, schema_version={version!r}"
        )
    return model, str(SchemaVersion.parse(version))


REGISTRY: Final = ModelRegistry(BUILTIN_MODULES)
"""The registry of the models msw reads and writes."""

register = REGISTRY.register
lookup = REGISTRY.lookup
load_document = REGISTRY.load
