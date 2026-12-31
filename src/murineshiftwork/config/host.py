"""The host file: what one executing host knows about itself.

``~/.msw-machine.yaml`` (found through :func:`msw_plugin_api.host.host_config_path`)
names the machine this host is, the values of its ``paths``, the endpoints of its
services, where its secrets come from and its run policy. It is applied when a run
is bound on that host, never when a run is resolved, so a run resolved by a server
and one resolved on the rig come out the same.

It holds no settings and no entities: a key the config owns (``settings``,
``devices``, ``setups`` ...) is refused, so nothing a run depends on can hide in a
file that is not part of the config.

==================  ================================================================
``machine``         the machine this host is; a run for another machine is refused
``paths``           ``${paths.<name>}`` values for path fields and secret files
``services``        per service, the endpoint keys this host supplies (``url``);
                    merged over the machine's service block at bind.
                    ``camera_agents`` is this host's camera agents: ``<agent>:
                    {url}`` per agent the config names, and ``token: {secret:
                    <name>}`` sent to all of them
``secrets``         ``{file: path}`` or ``{env: VAR}`` per secret name
``policy``          ``package_mismatch``: ``refuse`` (default) or ``warn``
``server``          the server this host's agent registers with (server work)
==================  ================================================================
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from msw_plugin_api.secrets import secret_ref_name
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from murineshiftwork.config.endpoints import CAMERA_AGENTS_SERVICE, CAMERA_AGENTS_TOKEN
from murineshiftwork.config.errors import ConfigError, SchemaVersionError
from murineshiftwork.config.models import SECTIONS
from murineshiftwork.config.schema import schema_minor
from murineshiftwork.config.strict_yaml import load_yaml, read_config_text

HOST_SCHEMA_VERSION = 3

_CONFIG_KEYS = frozenset(
    {*SECTIONS, "settings", "devices", "boxes", "uses", "requires", "identity"}
)


class HostFileError(ConfigError):
    """The host file is missing where one is needed, or does not validate."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SecretDefinition(_Strict):
    """Where one secret comes from on this host: exactly one of ``file`` or ``env``."""

    file: str | None = None
    env: str | None = None

    @model_validator(mode="after")
    def _one(self) -> SecretDefinition:
        if (self.file is None) == (self.env is None):
            raise ValueError("a secret is defined by exactly one of file or env")
        return self


class HostPolicy(_Strict):
    """How this host treats a run resolved with other package versions, and where
    its runs' state updates go."""

    package_mismatch: Literal["refuse", "warn"] = "refuse"
    state_write: Literal["tree", "return"] | None = None
    """Where this machine's runs write their state: ``tree`` (the config tree's
    ``state/``) or ``return`` (nothing on disk; the run's result carries it).
    ``None`` leaves it to the run: ``tree`` with a config tree, else ``return``."""


class HostFile(_Strict):
    """``~/.msw-machine.yaml``, schema 3."""

    schema_version: int | str
    """``3`` or ``"3.<minor>"``, checked by :func:`parse_host_file`."""
    machine: str = Field(min_length=1)
    paths: dict[str, str] = Field(default_factory=dict)
    services: dict[str, dict[str, Any]] = Field(default_factory=dict)
    secrets: dict[str, SecretDefinition] = Field(default_factory=dict)
    policy: HostPolicy = Field(default_factory=HostPolicy)
    server: dict[str, Any] | None = None

    @model_validator(mode="after")
    def _camera_agents(self) -> HostFile:
        block = self.services.get(CAMERA_AGENTS_SERVICE)
        if block is None:
            return self
        where = f"services.{CAMERA_AGENTS_SERVICE}"
        problems = []
        for name, value in block.items():
            if name == CAMERA_AGENTS_TOKEN:
                if secret_ref_name(value) is None:
                    problems.append(
                        f"{where}.{name}: the agents' token is a secret reference, "
                        "{secret: <name>}, defined under secrets"
                    )
                continue
            if not isinstance(value, dict) or set(value) != {"url"}:
                problems.append(
                    f"{where}.{name}: a camera agent is {{url: <its API URL>}}"
                )
            elif not isinstance(value["url"], str) or not value["url"]:
                problems.append(f"{where}.{name}.url: must be a non-empty string")
        if problems:
            raise ValueError("; ".join(problems))
        return self


def parse_host_file(data: Any, label: str = "host file") -> HostFile:
    """Validate a host file's content.

    Raises:
        SchemaVersionError: ``schema_version`` is not schema 3, or a minor this
            package does not read.
        HostFileError: a config section is present, or the content does not validate.
    """
    if not isinstance(data, dict):
        raise HostFileError(f"{label}: a host file must be a mapping")
    version = data.get("schema_version")
    if schema_minor(version, label) is None:
        raise SchemaVersionError(
            f"{label}: schema_version is {version!r}; a schema 3 host file is "
            f"needed (msw config migrate writes host/<machine>.yaml)"
        )
    config_keys = sorted(str(k) for k in data if k in _CONFIG_KEYS)
    if config_keys:
        raise HostFileError(
            f"{label}: {config_keys} belong to the config, not the host file; "
            "the host file holds machine, paths, services, secrets, policy, server"
        )
    try:
        return HostFile.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, e['loc'])) or '(file)'}: {e['msg']}"
            for e in exc.errors()
        )
        raise HostFileError(f"{label}: {problems}") from exc


def load_host_file(path: str | Path | None = None) -> HostFile:
    """Read and validate the host file (``path``, else this host's lookup order).

    Raises:
        HostFileError: there is no host file, only the old flat one, or it does
            not validate.
        SchemaVersionError: as :func:`parse_host_file`.
    """
    from msw_plugin_api.host import SOURCE_LEGACY, host_config_path

    if path is None:
        location = host_config_path()
        if location.source == SOURCE_LEGACY or not location.exists:
            raise HostFileError(
                f"no schema 3 host file (looked for {location.path}); copy the "
                "migrated host/<machine>.yaml there or set MSW_MACHINE_CONFIG"
            )
        path = location.path
    path = Path(path)
    try:
        text = read_config_text(path)
    except OSError as exc:
        raise HostFileError(f"cannot read host file {path}: {exc}") from exc
    return parse_host_file(load_yaml(text, str(path)), str(path))
