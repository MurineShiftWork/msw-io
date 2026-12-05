"""Config model v3: document models, strict fragment loader, and the run resolver.

Typical use::

    from murineshiftwork.config import RunRequest, load_config, resolve

    config = load_config("path/to/config", source=RunSource(revision="<commit>"))
    request = RunRequest.session(setup="a", subject="abc002_m0002", task="task-a")
    run = resolve(config, request, package_defaults=defaults, task_version=3)
    payload = run.to_json()  # send to the executing host
    same = ResolvedRun.from_json(payload)  # checks versions and the content hash

Three rules hold throughout:

- Authored config files are strict (strict YAML, unknown keys refused); the
  resolved payload is tolerant within its major ``payload_version``.
- A resolved run is immutable once hashed, and shares nothing with the config.
- The host file is applied when a run is bound on the executing host, never when it
  is resolved; nothing here reads it, touches hardware, or reads secret values.
"""

from murineshiftwork.config.canonical import canonical_json, sha256_hex
from murineshiftwork.config.errors import (
    ConfigError,
    ConfigSyntaxError,
    ConfigValidationError,
    ContentHashError,
    PayloadVersionError,
    RequirementError,
    SchemaVersionError,
    UnknownNameError,
    UnresolvedReferenceError,
)
from murineshiftwork.config.frozen import FrozenDict
from murineshiftwork.config.ids import new_entity_id
from murineshiftwork.config.loader import LoadedConfig, load_config, merge_fragments
from murineshiftwork.config.merge import INHERIT
from murineshiftwork.config.models import (
    DEVICE_TYPES,
    ROLE_DEVICE_TYPES,
    ROLES,
    SCHEMA_VERSION,
    SECTIONS,
    Box,
    Calibration,
    CalibrationPoint,
    ConfigDocument,
    Device,
    Identity,
    Machine,
    Port,
    PortReward,
    Settings,
    Setup,
    Subject,
    SubjectState,
    Task,
    Valve,
)
from murineshiftwork.config.request import (
    ContainerRef,
    GroupRef,
    RunKind,
    RunRequest,
    new_run_id,
)
from murineshiftwork.config.resolve import defaults_sha256, resolve
from murineshiftwork.config.run import (
    HASH_SCOPE,
    KNOWN_FEATURES,
    LEVELS,
    PAYLOAD_VERSION,
    EntityRef,
    Level,
    ResolvedMachine,
    ResolvedRun,
    RunSource,
    Source,
    TaskRef,
)
from murineshiftwork.config.strict_yaml import load_yaml

__all__ = [
    "DEVICE_TYPES",
    "HASH_SCOPE",
    "INHERIT",
    "KNOWN_FEATURES",
    "LEVELS",
    "PAYLOAD_VERSION",
    "ROLES",
    "ROLE_DEVICE_TYPES",
    "SCHEMA_VERSION",
    "SECTIONS",
    "Box",
    "Calibration",
    "CalibrationPoint",
    "ConfigDocument",
    "ConfigError",
    "ConfigSyntaxError",
    "ConfigValidationError",
    "ContainerRef",
    "ContentHashError",
    "Device",
    "EntityRef",
    "FrozenDict",
    "GroupRef",
    "Identity",
    "Level",
    "LoadedConfig",
    "Machine",
    "PayloadVersionError",
    "Port",
    "PortReward",
    "RequirementError",
    "ResolvedMachine",
    "ResolvedRun",
    "RunKind",
    "RunRequest",
    "RunSource",
    "SchemaVersionError",
    "Settings",
    "Setup",
    "Source",
    "Subject",
    "SubjectState",
    "Task",
    "TaskRef",
    "UnknownNameError",
    "UnresolvedReferenceError",
    "Valve",
    "canonical_json",
    "defaults_sha256",
    "load_config",
    "load_yaml",
    "merge_fragments",
    "new_entity_id",
    "new_run_id",
    "resolve",
    "sha256_hex",
]
