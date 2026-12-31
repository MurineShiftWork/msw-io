"""Exceptions raised while loading and resolving a config document.

Every error derives from :class:`ConfigError`, so ``except ConfigError`` catches YAML
errors, refused values, model validation errors and resolution errors alike.
"""

from __future__ import annotations

from murineshiftwork.components.registry import RegistryError


class ConfigError(ValueError):
    """Base class for config loading and resolution errors."""


class ConfigSyntaxError(ConfigError):
    """A file is not valid YAML or uses a construct the strict loader refuses."""


class ConfigValidationError(ConfigError):
    """The merged document does not match the config models; names the files."""


class SchemaVersionError(ConfigError, RegistryError):
    """A config file or payload declares a schema version this package does not read.

    It is also a :class:`~murineshiftwork.components.registry.RegistryError`, so one
    ``except`` catches every schema-version refusal.
    """


class PayloadVersionError(SchemaVersionError):
    """A payload names another model or major ``schema_version``, or needs an
    unknown feature."""


class UnknownNameError(ConfigError):
    """A run names a setup, machine, task, subject, mode or entity that is not defined."""


class RequirementError(ConfigError):
    """The setup cannot serve the task: a role is missing, of the wrong device type,
    or a rewarded port has no calibrated valve."""


class UnresolvedReferenceError(ConfigError):
    """An entity references a file that could not be inlined into the resolved run."""


class ContentHashError(ConfigError):
    """A resolved run's content hash does not match its payload."""


class StaleStateError(ConfigError):
    """A request is based on a subject state revision that is no longer in force."""
