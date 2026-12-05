"""Strict YAML for config files: every refused construct names its file and line."""

from __future__ import annotations

import math

import pytest

from murineshiftwork.config import (
    INHERIT,
    ConfigError,
    ConfigSyntaxError,
    load_config,
    load_yaml,
    merge_fragments,
)


def test_reads_the_one_spelling():
    text = (
        "a: 1\nb: -2\nc: 0.5\nd: 1.5e-3\ne: true\nf: False\ng: null\nh: ~\ni:\n"
        "j: 2026-11-10\nk: 2025-08-07T10:11:56\nl: 'on'\nm: ephys-pc:37497\n"
        "n: Port1In\no: 0\np: '0755'\n7: seven\nq: <inherit>\n"
    )
    assert load_yaml(text, "f") == {
        "a": 1,
        "b": -2,
        "c": 0.5,
        "d": 0.0015,
        "e": True,
        "f": False,
        "g": None,
        "h": None,
        "i": None,
        "j": "2026-11-10",
        "k": "2025-08-07T10:11:56",
        "l": "on",
        "m": "ephys-pc:37497",
        "n": "Port1In",
        "o": 0,
        "p": "0755",
        7: "seven",
        "q": INHERIT,
    }


@pytest.mark.parametrize(
    "text",
    [
        "enabled: yes",
        "enabled: No",
        "enabled: off",
        "on: post_task",
        "mode: 0755",
        "mode: 0o755",
        "mask: 0x1F",
        "bits: 0b101",
        "time: 12:30",
        "time: 1:30:00",
        "n: 1_000",
        "x: 1e3",
        "x: 1.0e3",
        "x: .5E5",
    ],
)
def test_refuses_yaml_1_1_scalars(text):
    with pytest.raises(ConfigSyntaxError, match=r"reads differently.*\n.*line 1"):
        load_yaml(text, "setups/a.yaml")


@pytest.mark.parametrize("text", ["x: .nan", "x: .inf", "x: -.Inf", "x: 1.0e+999"])
def test_refuses_non_finite_floats(text):
    with pytest.raises(ConfigSyntaxError, match="setups/a.yaml"):
        load_yaml(text, "setups/a.yaml")


def test_refuses_duplicate_keys_with_the_line():
    with pytest.raises(ConfigSyntaxError, match=r"duplicate key 'a'.*\n.*line 3"):
        load_yaml("a: 1\nb: 2\na: 3\n", "machines/m.yaml")
    with pytest.raises(ConfigSyntaxError, match="duplicate key"):
        load_yaml("valves:\n  1: {x: 1}\n  1: {x: 2}\n", "machines/m.yaml")


@pytest.mark.parametrize("text", ["k: {1: a, '1': b}", "k: {'2': a, 2: b}"])
def test_refuses_keys_colliding_as_strings(text):
    with pytest.raises(ConfigSyntaxError, match="collide as strings"):
        load_yaml(text, "f")


@pytest.mark.parametrize("text", ["true: 1", "~: 1", "1.5: x", "[a]: 1", "{a: 1}: 2"])
def test_refuses_keys_that_are_not_strings_or_integers(text):
    with pytest.raises(ConfigSyntaxError, match="keys must be strings or integers"):
        load_yaml(text, "f")


@pytest.mark.parametrize(
    "text",
    [
        "a: !!binary aGk=",
        "a: !!python/object:os.system x",
        "a: !!str 1",
        "a: !!set {x}",
        "a: !custom x",
        "a: !inherit",
        "a: !inherit x",
        "a: ! x",
    ],
)
def test_refuses_tags(text):
    with pytest.raises(ConfigSyntaxError, match="tag .* is not allowed"):
        load_yaml(text, "f")


def test_refuses_the_merge_key():
    with pytest.raises(ConfigSyntaxError, match="'<<'"):
        load_yaml("base: &b {x: 1}\nother:\n  <<: *b\n", "f")


def test_quoting_makes_a_string():
    assert load_yaml("a: 'yes'\nb: \"12:30\"\nc: '1e3'\n", "f") == {
        "a": "yes",
        "b": "12:30",
        "c": "1e3",
    }


def test_loader_uses_strict_yaml_for_tree_files(tmp_path):
    (tmp_path / "setups").mkdir()
    (tmp_path / "setups" / "a.yaml").write_text(
        "schema_version: 3\nsetups:\n  a: {machine: m, settings: {x: on}}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigSyntaxError, match=r"setups/a\.yaml.*\n.*line 3"):
        load_config(tmp_path)


def test_in_memory_fragments_refuse_collisions_and_non_finite_numbers():
    base = {"schema_version": 3}
    settings_cases = [{"k": {1: "a", "1": "b"}}, {"x": math.nan}, {"x": math.inf}]
    for settings in settings_cases:
        fragment = {**base, "tasks": {"t": {"settings": settings}}}
        with pytest.raises(ConfigError, match="^f:"):
            merge_fragments([("f", fragment)])
    with pytest.raises(ConfigError, match="no JSON form"):
        merge_fragments([("f", {**base, "tasks": {"t": {"settings": {"b": b"x"}}}})])


def test_box_numbers_refuse_leading_zeros():
    fragment = {
        "schema_version": 3,
        "machines": {"m": {"boxes": {"k": {"ports": {"01": {}}}}}},
    }
    with pytest.raises(ConfigError, match="plain positive integer"):
        merge_fragments([("f", fragment)])
