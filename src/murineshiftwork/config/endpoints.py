"""Endpoints and secrets the config may not hold.

Where a service or a camera agent is, and the token it is sent, are facts of the
executing host: the host file holds them (``services``), the config only names
them. Otherwise a config file, a ``-f`` fragment or a request could choose where a
host secret is sent, or carry a secret into the resolved run (``run.json``).

Checked here, beside the service check of :mod:`murineshiftwork.config.models`:

- **Secret values.** A secret-like key (``token``, ``password``, ``secret``,
  ``api_key``, ``key`` ...) with a string value in a device section of the config,
  or in a file a device references (inlined into the run at resolve). A device
  field that takes a secret takes ``{secret: <name>}``, read from the host at
  bind: in a device section that shape is a name, not a value, and passes this
  check (the device's schema decides whether the field takes it). In a file a
  device references the check is unchanged: its content is inlined into the run.
  This is a lint on names, not a guard: a secret under a neutral key, or a whole
  secret file, passes it; references are contained and secrets directories are
  never read (:func:`~murineshiftwork.config.resolve.read_reference_file`).
- **Camera endpoints.** A URL, host or port key (``url``, ``api_url``, ``host``,
  ``port`` ...) in a camera device or a referenced device file. A camera agent's
  address is the host file's ``services.camera_agents.<agent>.url``; the config
  names the agent only (the keys of the referenced file's ``agents``).

Serial devices keep their ``port`` (a device node, not a network endpoint), so the
endpoint rule applies to camera devices and referenced files only.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any, Final

from msw_plugin_api.secrets import secret_ref_name

CAMERA_AGENTS_SERVICE: Final = "camera_agents"
"""Host file service holding the camera agents' addresses and their token."""
CAMERA_AGENTS_TOKEN: Final = "token"
"""Key of ``services.camera_agents`` naming the agents' token; no agent has this name."""

_SECRET_NAMES: Final = frozenset(
    {"token", "password", "passwd", "secret", "key", "apikey", "credential"}
)
_SECRET_SUFFIXES: Final = ("_token", "_password", "_secret", "_key", "_credential")
_ENDPOINT_NAMES: Final = frozenset(
    {"url", "uri", "host", "hostname", "port", "address", "ip"}
)
_ENDPOINT_SUFFIXES: Final = ("_url", "_uri", "_host", "_hostname", "_port", "_address")

SECRET_MESSAGE: Final = (
    "a secret written in the config; secrets come from the host file "
    "({secret: <name>} where a field takes one)"
)
ENDPOINT_MESSAGE: Final = (
    "endpoints (url, host, port) are host facts, not camera config; remove it "
    "(a camera agent's address goes in the host file at "
    "services.camera_agents.<agent>.url)"
)

KeyPath = tuple[str, ...]


def is_secret_key(key: Any) -> bool:
    """Whether ``key`` names a secret (``token``, ``api_key``, ``db_password`` ...)."""
    name = str(key).lower().replace("-", "_")
    return name in _SECRET_NAMES or name.endswith(_SECRET_SUFFIXES)


def is_endpoint_key(key: Any) -> bool:
    """Whether ``key`` names a network endpoint (``url``, ``api_url``, ``host`` ...)."""
    name = str(key).lower().replace("-", "_")
    return name in _ENDPOINT_NAMES or name.endswith(_ENDPOINT_SUFFIXES)


def _walk(value: Any, path: KeyPath) -> Iterator[tuple[KeyPath, Any, Any]]:
    """Every ``(path, key, value)`` of the mappings inside ``value``."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            here = (*path, str(key))
            yield here, key, item
            yield from _walk(item, here)
    elif isinstance(value, list | tuple):
        for i, item in enumerate(value):
            yield from _walk(item, (*path, str(i)))


def _walk_values(
    value: Any, path: KeyPath, refs: bool
) -> Iterator[tuple[KeyPath, Any, Any]]:
    """:func:`_walk`, not entering a ``{secret: <name>}`` reference when ``refs``."""
    if refs and secret_ref_name(value) is not None:
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            here = (*path, str(key))
            if refs and secret_ref_name(item) is not None:
                continue
            yield here, key, item
            yield from _walk_values(item, here, refs)
    elif isinstance(value, list | tuple):
        for i, item in enumerate(value):
            yield from _walk_values(item, (*path, str(i)), refs)


def secret_values(
    value: Any, path: KeyPath = (), *, refs: bool = False
) -> Iterator[KeyPath]:
    """The path of every secret-like key holding a string (a written secret).

    With ``refs``, a ``{secret: <name>}`` reference is a name, not a value: it is
    not entered, so its ``secret`` key is no written secret.
    """
    for here, key, item in _walk_values(value, path, refs):
        if isinstance(item, str) and is_secret_key(key):
            yield here


def endpoint_entries(value: Any, path: KeyPath = ()) -> Iterator[KeyPath]:
    """The path of every endpoint key with a value."""
    for here, key, item in _walk(value, path):
        if item is not None and is_endpoint_key(key):
            yield here


def _endpoint_message(path: KeyPath) -> str:
    """The refusal of an endpoint at ``path``; names the host key of an agent's URL."""
    for i in range(len(path) - 2):
        if path[i] == "agents" and is_endpoint_key(path[i + 2]):
            agent = path[i + 1]
            return (
                "camera agent endpoints are host facts; put the URL in the host "
                f"file at services.{CAMERA_AGENTS_SERVICE}.{agent}.url"
            )
    return ENDPOINT_MESSAGE


def device_problems(device: Any, path: KeyPath) -> list[tuple[KeyPath, str]]:
    """Written secrets in a device section, and endpoints in a camera device.

    A device field may hold a ``{secret: <name>}`` reference: it names a secret
    the host supplies at bind and is no written secret. Whether the field takes
    one is the device's schema to decide."""
    out = [(where, SECRET_MESSAGE) for where in secret_values(device, path, refs=True)]
    if isinstance(device, Mapping) and device.get("type") == "cameras":
        out += [(where, ENDPOINT_MESSAGE) for where in endpoint_entries(device, path)]
    return sorted(out)


def reference_problems(content: Any) -> list[tuple[KeyPath, str]]:
    """Written secrets and endpoints in a file a device references."""
    out = [(where, SECRET_MESSAGE) for where in secret_values(content)]
    out += [(where, _endpoint_message(where)) for where in endpoint_entries(content)]
    return sorted(out)


def config_device_problems(raw: Mapping[str, Any]) -> list[tuple[KeyPath, str]]:
    """:func:`device_problems` of every device of every machine of a document."""
    out: list[tuple[KeyPath, str]] = []
    for m_name, machine in (raw.get("machines") or {}).items():
        devices = machine.get("devices") if isinstance(machine, Mapping) else None
        if not isinstance(devices, Mapping):
            continue
        for d_name, device in devices.items():
            out += device_problems(
                device, ("machines", str(m_name), "devices", str(d_name))
            )
    return out


__all__ = [
    "CAMERA_AGENTS_SERVICE",
    "CAMERA_AGENTS_TOKEN",
    "ENDPOINT_MESSAGE",
    "SECRET_MESSAGE",
    "config_device_problems",
    "device_problems",
    "endpoint_entries",
    "is_endpoint_key",
    "is_secret_key",
    "reference_problems",
    "secret_values",
]
