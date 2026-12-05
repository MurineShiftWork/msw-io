"""Version registry: declarations, lookup, and the guard over every registered model."""

from __future__ import annotations

import sys
import types
from typing import Literal

import pytest
from pydantic import BaseModel, ValidationError

from murineshiftwork.components import (
    REGISTRY,
    ModelRegistry,
    RegistrationError,
    RegistryError,
    SchemaVersion,
    VersionedModel,
    declaration_of,
    read_declaration,
)


class SessionV2(VersionedModel):
    model: Literal["msw.example"] = "msw.example"
    schema_version: str = "2.1"
    name: str


class SessionV3(VersionedModel):
    model: Literal["msw.example"] = "msw.example"
    schema_version: str = "3.0"
    title: str


@pytest.fixture
def registry() -> ModelRegistry:
    reg = ModelRegistry()
    reg.register(SessionV2)
    reg.register(SessionV3)
    return reg


def test_registered_models_declare_model_and_schema_version():
    """Guard: every model in the package registry declares both, with defaults."""
    for entry in REGISTRY:
        model, version = declaration_of(entry.cls)
        assert (model, version) == (entry.model, entry.version)
        instance_fields = entry.cls.model_fields
        assert instance_fields["model"].default == entry.model
        assert SchemaVersion.parse(instance_fields["schema_version"].default) == (
            entry.version
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2.1", SchemaVersion(2, 1)),
        ("10.0", SchemaVersion(10, 0)),
        (3, SchemaVersion(3, 0)),
    ],
)
def test_schema_version_parse(value, expected):
    assert SchemaVersion.parse(value) == expected
    assert str(expected) == f"{expected.major}.{expected.minor}"


@pytest.mark.parametrize("bad", ["2", "v2.1", "2.1.0", "02.1", 2.1, True, -1, None])
def test_schema_version_refusals(bad):
    with pytest.raises(ValueError):
        SchemaVersion.parse(bad)


def test_lookup_by_major(registry):
    assert registry.lookup("msw.example", "2.1") is SessionV2
    assert registry.lookup("msw.example", "2.7") is SessionV2
    assert registry.lookup("msw.example", "2.0") is SessionV2
    assert registry.lookup("msw.example", "3.0") is SessionV3
    with pytest.raises(RegistryError, match=r"registered majors: \[2, 3\]"):
        registry.lookup("msw.example", "4.0")
    with pytest.raises(RegistryError):
        registry.lookup("msw.other", "1.0")


def test_load_picks_the_class_and_keeps_newer_fields(registry):
    doc = registry.load({"model": "msw.example", "schema_version": "2.4", "name": "a"})
    assert isinstance(doc, SessionV2)
    newer = registry.load(
        {"model": "msw.example", "schema_version": "2.9", "name": "a", "added": 1}
    )
    assert newer.model_dump()["added"] == 1
    with pytest.raises(ValidationError, match="unknown keys"):
        registry.load(
            {"model": "msw.example", "schema_version": "2.9", "name": "a", "added": 1},
            keep_unknown=False,
        )
    with pytest.raises(RegistryError):
        registry.load({"name": "a"})


def test_round_trip_keeps_the_declaration(registry):
    doc = SessionV3(title="t")
    text = doc.model_dump_json()
    assert '"model":"msw.example"' in text and '"schema_version":"3.0"' in text
    assert registry.load(SessionV3.model_validate_json(text).model_dump()) == doc


@pytest.mark.parametrize(
    "bad",
    [
        {"model": "msw.other", "schema_version": "2.1", "name": "a"},
        {"model": "msw.example", "schema_version": "3.0", "name": "a"},
        {"model": "msw.example", "schema_version": "2", "name": "a"},
    ],
)
def test_versioned_model_refuses_other_declarations(bad):
    with pytest.raises(ValidationError):
        SessionV2.model_validate(bad)


def test_read_declaration():
    assert read_declaration({"model": "msw.x", "schema_version": 3}) == ("msw.x", "3.0")
    assert read_declaration({"other": 1}) is None
    with pytest.raises(ValueError):
        read_declaration({"model": "msw.x"})
    with pytest.raises(ValueError):
        read_declaration({"schema_version": "1.0"})


class NoDeclaration(BaseModel):
    name: str


class NoDefault(BaseModel):
    model: Literal["msw.nodefault"]
    schema_version: str = "1.0"


class NotLiteral(BaseModel):
    model: str = "msw.notliteral"
    schema_version: str = "1.0"


class BadName(BaseModel):
    model: Literal["Session"] = "Session"
    schema_version: str = "1.0"


class BadVersion(BaseModel):
    model: Literal["msw.badversion"] = "msw.badversion"
    schema_version: str = "one"


@pytest.mark.parametrize(
    "cls", [NoDeclaration, NoDefault, NotLiteral, BadName, BadVersion]
)
def test_register_refuses_undeclared_classes(cls):
    with pytest.raises(RegistrationError):
        ModelRegistry().register(cls)


def test_register_refuses_a_second_class_for_one_major(registry):
    class Other(VersionedModel):
        model: Literal["msw.example"] = "msw.example"
        schema_version: str = "2.0"

    with pytest.raises(RegistrationError, match="already"):
        registry.register(Other)
    registry.register(SessionV2)  # registering the same class again is a no-op


def test_plain_model_with_integer_version_registers():
    class Config(BaseModel):
        model: Literal["msw.config"] = "msw.config"
        schema_version: Literal[3] = 3

    reg = ModelRegistry()
    reg.register(Config)
    assert reg.lookup("msw.config", 3) is Config
    assert reg.lookup("msw.config", "3.0") is Config


def test_builtin_modules_are_imported_on_first_lookup(monkeypatch, tmp_path):
    reg = ModelRegistry(("_msw_probe_models",))
    holder = types.ModuleType("_msw_probe_holder")
    holder.__dict__["registry"] = reg
    monkeypatch.setitem(sys.modules, "_msw_probe_holder", holder)
    (tmp_path / "_msw_probe_models.py").write_text(
        "from typing import Literal\n"
        "from murineshiftwork.components import VersionedModel\n"
        "from _msw_probe_holder import registry\n"
        "@registry.register\n"
        "class Probe(VersionedModel):\n"
        "    model: Literal['msw.probe'] = 'msw.probe'\n"
        "    schema_version: str = '1.0'\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "_msw_probe_models", raising=False)
    assert reg.lookup("msw.probe", "1.0").__name__ == "Probe"
    assert [e.model for e in reg] == ["msw.probe"]
    monkeypatch.delitem(sys.modules, "_msw_probe_models")


def test_json_schema_id(registry):
    entry = registry.entry("msw.example", "3.0")
    schema = entry.json_schema()
    assert schema["$id"] == "msw/msw.example/3.0"
    assert schema["properties"]["model"]["const"] == "msw.example"
