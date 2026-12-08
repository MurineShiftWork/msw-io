# API Reference

## Session readers

### Batch loading

::: murineshiftwork.readers.batch.load_session
    options:
      show_source: false

::: murineshiftwork.readers.batch.load_acquisition
    options:
      show_source: false

::: murineshiftwork.readers.batch.load_subject
    options:
      show_source: false

### Session model

::: murineshiftwork.readers.models.MswSession
    options:
      members: true
      show_source: false

### Validation

::: murineshiftwork.readers.validate.ValidationResult
    options:
      members: true
      show_source: false

::: murineshiftwork.readers.validate.validate_session
    options:
      show_source: false

::: murineshiftwork.readers.container.validate_session_container
    options:
      show_source: false

::: murineshiftwork.namespace.manifest.ACQUISITION_STATUSES

::: murineshiftwork.namespace.manifest_merge.read_session_manifest
    options:
      show_source: false

### Low-level reader

::: murineshiftwork.readers.session.read_session_data
    options:
      show_source: false

---

## Namespace utilities

::: murineshiftwork.namespace.paths.generate_session_paths
    options:
      show_source: false

::: murineshiftwork.namespace.paths.parse_session_basename
    options:
      show_source: false

---

## IO codec

::: murineshiftwork.io.save_trial_data
    options:
      show_source: false

::: murineshiftwork.io.load_trial_data
    options:
      show_source: false

---

## Namespace migration

::: murineshiftwork.namespace.migrate.run
    options:
      show_source: false

::: murineshiftwork.namespace.migrate.audit
    options:
      show_source: false

## Shared components

Units, reward, valve calibration, statuses, trial time and clocks, and the registry of
file models (`model` + `schema_version`). The config and session models build on them.

::: murineshiftwork.components
    options:
      show_source: false

::: murineshiftwork.components.units
    options:
      members: true
      show_source: false

::: murineshiftwork.components.reward
    options:
      members: true
      show_source: false

::: murineshiftwork.components.calibration
    options:
      members: true
      show_source: false

::: murineshiftwork.components.status
    options:
      members: true
      show_source: false

::: murineshiftwork.components.timing
    options:
      members: true
      show_source: false

::: murineshiftwork.components.registry
    options:
      members: true
      show_source: false

## Config (schema version 3)

::: murineshiftwork.config
    options:
      show_source: false

::: murineshiftwork.config.loader.load_config
    options:
      show_source: false

::: murineshiftwork.config.strict_yaml
    options:
      members: false
      show_source: false

::: murineshiftwork.config.merge
    options:
      members: false
      show_source: false

::: murineshiftwork.config.request.RunRequest
    options:
      members: true
      show_source: false

::: murineshiftwork.config.request
    options:
      members: [parse_set]
      show_source: false

::: murineshiftwork.config.resolve
    options:
      members: [resolve, check_reference, defaults_sha256]
      show_source: false

::: murineshiftwork.config.provenance
    options:
      members: [Resolution, Provenance, LeafProvenance, ValueOrigin]
      show_source: false

::: murineshiftwork.config.canonical
    options:
      show_source: false

::: murineshiftwork.config.ids
    options:
      show_source: false

::: murineshiftwork.config.run.ResolvedRun
    options:
      members: true
      show_source: false

::: murineshiftwork.config.models
    options:
      members: true
      show_source: false

## Run results and outputs

::: murineshiftwork.session_model.result
    options:
      members: [RunResult, RunMessage, state_conflict_warnings]
      show_source: false

::: murineshiftwork.output.connector
    options:
      members: [OutputConnector]
      show_source: false

::: murineshiftwork.output.files
    options:
      members: [FilesConnector]
      show_source: false

::: murineshiftwork.output.state_apply
    options:
      members: [apply_subject_state, AppliedState]
      show_source: false

## Reading v2 config trees

::: murineshiftwork.config.v2.reader
    options:
      members: [read_v2_tree, V2Reading, Issue]
      show_source: false

::: murineshiftwork.config.v2.aliases
    options:
      members: [AliasTable, Alias, Translation, CONVERSIONS]
      show_source: false
