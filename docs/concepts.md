# Concepts

## Session namespace

Every MSW session has a canonical basename that encodes three fields
separated by double underscores:

```
{subject}__{datetime}__{task}
```

Example: `mouse_01__20260514_143022_123456__gonogo`

Two datetime precisions are defined:

| Version | Precision | Example datetime |
|---|---|---|
| `v1` (current) | microseconds | `20260514_143022_123456` |
| `legacy` | seconds | `20210718_152153` |

`parse_session_basename` auto-detects the version.  `generate_session_paths`
always writes `v1`.

### Directory layout

A typical subject directory looks like:

```
/data/mouse_01/
  session__20260514_143022_123456__session_gonogo/   <- acquisition container
    mouse_01__20260514_143022_123456__gonogo/         <- session directory
      mouse_01__20260514_143022_123456__gonogo.msw.session.yaml
      mouse_01__20260514_143022_123456__gonogo.msw.jsonl
```

The *session directory* (innermost) is what `load_session` accepts.
The *acquisition container* is what `load_acquisition` accepts.

### Subject folder names

The namespace spec in use (`namespace.msw.yaml`, shipped with this package) decides
how a subject's folder is named. Its `subject_dir` block names the template field
the config's subject key fills (`key`), and the template's other fields are the
subject's identity fields: each is checked with the validator of the same name, and
those in `optional_fields` may be absent (dropped with the `_` before them). Spec
4.4 declares `{subject_id}_{animal_id}_{tag_id}` with `tag_id` optional. A spec
without the block declares no fields: the folder name is the key. `levels.subject`
keeps its permissive pattern, so folder names written before, including ones the
rule cannot build, still read.

In a schema 3 config a subject is defined once, as `subjects.<subject_id>`; a
`subject_id` field is refused. The fields the namespace declares are written under
`identity:` as strings, so a tag keeps its leading zeros. They sit there rather
than beside `settings` because `identity` already holds what names the animal: no
later file, `-f` file or `-ts` may change it, and runs copy it to `run.json`
verbatim. The folder name is computed when needed (`subject_dir()`,
`config.subject_dir_of()`) and never stored, so the config cannot drift from it.
`split_subject_dir()` splits an existing folder name with the same rule and checks
that it builds back. A test subject (key starting with `_`) carries none of the
fields; its folder name is its key.

`find_subject()` (`murineshiftwork.config`) selects a subject by its key, its
folder name or one of `identity.aliases`. Each name selects exactly one subject:
keys are unique, a folder name starts with its key, and an alias that names
another subject is refused when the config loads. Identity fields need not be
unique: one animal may be studied under two subject ids.

## Artifact formats

msw-io supports three on-disk formats, detected automatically:

| Format | Indicator | Era |
|---|---|---|
| `session_yaml` | `.msw.session.yaml` present | current (MSW >= 1.0) |
| `separate_json` | `.msw.settings.*.json` files | intermediate |
| `legacy` | `task_settings.py` present | pre-namespace |

All three formats are read into the same `MswSession` model.

## Trial data codec

Trial data is stored as newline-delimited JSON (JSONL) with the extension
`.msw.jsonl`.  The first line is a version header:

```json
{"_msw_version": "1.0.0"}
```

Each subsequent line is one trial dict.  Encoding rules:

- **Numpy arrays** - converted to plain lists
- **Python tuples** - encoded as `{"__tuple__": [...]}` so they survive
  the JSON round-trip (JSON arrays would lose the distinction)
- **Floats** - rounded to 4 decimal places to avoid floating-point drift

`load_trial_data` reverses the tuple encoding automatically.

Legacy `.pkl` sessions are also readable; they are loaded via
`pandas.read_pickle` and require `pyarrow` to be installed.

## MswSession model

`load_session` returns an `MswSession` Pydantic model.  Key fields:

| Field | Description |
|---|---|
| `df` | Trial DataFrame (one row per trial) |
| `settings_task` | Task parameter dict |
| `settings_process` | Process/acquisition metadata |
| `settings_ephys` | Ephys host-session linking block |
| `is_complete` | All required artifacts present and loadable |
| `is_ephys` | Ephys block present in the session |

## Namespace package

msw-io is a *namespace contributor*: its Python package lives at
`murineshiftwork.readers`, `murineshiftwork.io`, and
`murineshiftwork.namespace` - the same top-level namespace used by the
`murineshiftwork` acquisition stack.  Both packages can coexist in the
same environment; neither requires the other.

## Config schema versions

Every schema 3 config file (tree file, `-f` file, bundle entry) and the host file
declares `schema_version: 3` or `schema_version: "3.<minor>"`; `3` means `3.0`.
The minor is quoted because YAML reads `3.1` as a float (and `3.10` as `3.1`); an
unquoted number is refused with that hint.

- A minor only adds optional fields with a default, so software reading `3.M`
  reads every `3.N` with `N <= M`. `murineshiftwork.config.schema.SCHEMA_MINOR`
  is the highest minor this release reads.
- A file declaring a newer minor is refused in one line before any model reads
  it: `<file>: schema 3.<N> needs a newer msw (this one reads up to 3.<M>);
  upgrade msw`. The models refuse unknown keys, so without this check an older
  release would fail on the new field with a validation error, or a tolerant
  reader would drop a value whose meaning it does not know.
- A tree may mix minors; its version is the highest one. Each run records it as
  `config_schema_minor` in the resolved run (outside the payload hash: the same
  values give the same hash whatever version the files declare) and as
  `config.schema_minor` in the session file. A host refuses a resolved run of a
  newer minor the same way.
- A bundle entry carries the version its text declares, so a reader refuses a
  newer one before parsing the text.

To add a field in a new minor:

1. Add it to its model as optional, with a default that keeps today's behaviour
   (for example a port's `delivery: valve | pump`, default `valve`).
2. Bump `SCHEMA_MINOR`.
3. Files that use the field declare the new minor; the others keep theirs.
   Writers write the lowest version that holds what they write.
4. If existing trees need values filled in, migrate gets an upgrade step that
   writes them and the new version.

Removing a field or changing its meaning is a new major version.
