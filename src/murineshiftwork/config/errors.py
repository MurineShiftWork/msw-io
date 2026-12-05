"""Exceptions raised while loading and resolving a config document.

Every error derives from :class:`ConfigError`, so ``except ConfigError`` catches YAML
errors, refused values, model validation errors and resolution errors alike.
"""

from __future__ import annotations


class ConfigError(ValueError):
    """Base class for config loading and resolution errors."""


class ConfigSyntaxError(ConfigError):
    """A file is not valid YAML or uses a construct the strict loader refuses."""


class ConfigValidationError(ConfigError):
    """The merged document does not match the config models; names the files."""


class SchemaVersionError(ConfigError):
    """A config file or payload declares a schema version this loader does not read."""


class PayloadVersionError(ConfigError):
    """A payload has another major ``payload_version`` or needs an unknown feature."""


class UnknownNameError(ConfigError):
    """A run names a setup, machine, task, subject, mode or entity that is not defined."""


class RequirementError(ConfigError):
    """The setup cannot serve the task: a role is missing, of the wrong device type,
    or a rewarded port has no calibrated valve."""


class UnresolvedReferenceError(ConfigError):
    """An entity references a file that could not be inlined into the resolved run."""


class ContentHashError(ConfigError):
    """A resolved run's content hash does not match its payload."""
