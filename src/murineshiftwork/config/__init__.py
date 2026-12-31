"""Config model v3: document models, strict fragment loader, and the run resolver.

Typical use::

    from murineshiftwork.config import RunRequest, load_config, resolve

    config = load_config("path/to/config", source=RunSource(revision="<commit>"))
    request = RunRequest.session("a", "abc002", "task-a", sets=["barcode.bits=20"])
    run, provenance = resolve(config, request, package_defaults=defaults)
    payload = run.to_json()  # send to the executing host
    same = ResolvedRun.from_json(payload)  # checks versions and the content hash
    provenance["/settings/barcode/bits"].origin  # level, file, key path

The resolved run is the payload; its provenance is a separate object
(:class:`Provenance`) that never enters the payload or its hash.

Three rules hold throughout:

- Authored config files are strict (strict YAML, unknown keys refused); the
  resolved payload is tolerant within its major ``schema_version``.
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
    StaleStateError,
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
    Bpod,
    CameraGroup,
    Cameras,
    CameraUnit,
    ConfigDocument,
    Device,
    Identity,
    Machine,
    Port,
    Procedure,
    PulsePal,
    Scale,
    Settings,
    Setup,
    Sound,
    StageAxis,
    StageTower,
    StateMarker,
    Subject,
    SubjectState,
    Task,
    Valve,
    check_subject,
    state_revision,
    subject_dir_of,
)
from murineshiftwork.config.provenance import (
    ESSENTIAL_PARAMETERS,
    LeafProvenance,
    OriginKind,
    Override,
    Provenance,
    Resolution,
    ValueOrigin,
    payload_leaves,
)
from murineshiftwork.config.request import (
    ContainerRef,
    FileRef,
    GroupRef,
    RunKind,
    RunRequest,
    new_run_id,
    parse_set,
)
from murineshiftwork.config.resolve import defaults_sha256, resolve
from murineshiftwork.config.run import (
    HASH_SCOPE,
    KNOWN_FEATURES,
    LEVELS,
    PAYLOAD_VERSION,
    EntityRef,
    Level,
    ProcedureRef,
    ResolvedMachine,
    ResolvedNamespace,
    ResolvedRun,
    RunSource,
    TaskRef,
    Translation,
)
from murineshiftwork.config.schema import SCHEMA_MINOR, schema_minor, schema_text
from murineshiftwork.config.settings import (
    ALLOWED_LEVELS,
    SettingsEnvelope,
    allowed_levels,
    level_problems,
)
from murineshiftwork.config.strict_yaml import load_yaml
from murineshiftwork.config.subjects import SubjectMatch, find_subject, subject_names

__all__ = [
    "DEVICE_TYPES",
    "HASH_SCOPE",
    "INHERIT",
    "KNOWN_FEATURES",
    "LEVELS",
    "PAYLOAD_VERSION",
    "ROLES",
    "ROLE_DEVICE_TYPES",
    "SCHEMA_MINOR",
    "SCHEMA_VERSION",
    "SECTIONS",
    "Box",
    "ConfigDocument",
    "ConfigError",
    "ConfigSyntaxError",
    "ConfigValidationError",
    "ContainerRef",
    "ContentHashError",
    "Bpod",
    "CameraGroup",
    "CameraUnit",
    "Cameras",
    "Device",
    "PulsePal",
    "Scale",
    "Sound",
    "StageAxis",
    "StageTower",
    "EntityRef",
    "FrozenDict",
    "GroupRef",
    "Identity",
    "ALLOWED_LEVELS",
    "SettingsEnvelope",
    "allowed_levels",
    "level_problems",
    "Level",
    "LoadedConfig",
    "Machine",
    "PayloadVersionError",
    "Port",
    "RequirementError",
    "ResolvedMachine",
    "ResolvedNamespace",
    "Translation",
    "ResolvedRun",
    "RunKind",
    "RunRequest",
    "RunSource",
    "SchemaVersionError",
    "Settings",
    "Setup",
    "Subject",
    "SubjectMatch",
    "SubjectState",
    "Task",
    "TaskRef",
    "StaleStateError",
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
    "schema_minor",
    "schema_text",
    "sha256_hex",
    "state_revision",
    "check_subject",
    "subject_dir_of",
    "find_subject",
    "subject_names",
    "payload_leaves",
    "parse_set",
    "ESSENTIAL_PARAMETERS",
    "Override",
    "FileRef",
    "LeafProvenance",
    "OriginKind",
    "Procedure",
    "ProcedureRef",
    "Provenance",
    "Resolution",
    "StateMarker",
    "ValueOrigin",
]
