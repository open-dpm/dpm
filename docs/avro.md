# Avro checks

DPM uses the runtime dependency `avro==1.12.2`. Schemas remain standard Avro JSON.
Native schemas retain full names, namespaces, defaults and annotations. The
format-neutral prototype is not used to decide compatibility.

The `dpm-avro-v2` profile supports:

| Declaration | Supported |
| --- | --- |
| Primitives | `string`, `boolean`, `int`, `long`, `float`, `double`, `bytes` |
| Logical types | `decimal` on `bytes` or `fixed`, `date`, `time-millis`, `time-micros`, `timestamp-millis`, `timestamp-micros`, `uuid` |
| Complex types | nested records, `array`, `map`, `enum`, `fixed` |
| Unions | two branches, one of them `null`, in either order |

Use `decimal` for money: `double` cannot represent most amounts exactly.

Aliases, unions of several types, enum defaults, other logical types and a second
reference to an already declared named type return `unsupported` and a nonzero exit.
This limits DPM's checked profile, not the Avro format.

Malformed schemas, duplicate fields, unknown base types and invalid defaults in
the supported profile return `cannot_validate`. Defaults must have the field's
JSON type and numeric range; booleans are not integers. Missing defaults differ
from explicit `null`. Nullability depends on a `null` branch, not a default or
the custom `required: false` property.

Binary reader/writer probes exposed gaps in the pinned native API:

| Case | DPM behavior |
| --- | --- |
| Checker accepts a reader alias, but `DatumReader` ignores it | Aliases are excluded; no custom data rewriting |
| Checker accepts different full names, but the reader rejects them | Native `Schema.match` must also succeed |
| Default matches a later union branch, but the reader uses the first | `unsupported`, rather than an invalid-schema claim |
| JSON integer default for `double` passes the checker but fails the reader | `unsupported`; a floating JSON value such as `1.0` works |
| Checker ignores `decimal` precision/scale and other logical types | The annotations must be identical; a different scale would change the amount |
| Checker accepts `string` ↔ `bytes` and promotions inside arrays or maps, but the reader refuses them | Incompatible |
| Checker accepts a new enum symbol when the reader has a default, but the reader ignores that default | Incompatible; enum defaults are `unsupported` |
| Unknown logical annotation falls back to a primitive | `unsupported`; no silent fallback |

The [Avro specification](https://avro.apache.org/docs/1.12.0/specification/) allows
aliases and defaults matching a union branch. These restrictions concern the
checked Python [reader](https://github.com/apache/avro/blob/release-1.12.2/lang/py/avro/io.py)
and [checker](https://github.com/apache/avro/blob/release-1.12.2/lang/py/avro/compatibility.py).

`breaking-changes` reports both pairs:

- **backward:** old writer → new reader;
- **forward:** new writer → old reader.

Both are required for a paired branch. A new enum symbol is therefore a breaking change: existing readers cannot decode it. Version rules also cover fields of nested records, arrays and maps. Either incompatibility fails
the check with nonzero exit. Unsupported or unavailable checks cannot be consumed
as completed change reports. An unchanged comparison has no new pair to evaluate;
an added or removed branch has no pair and does not establish lifecycle safety.

Field/metadata changes and defaults appear separately from these pairs.
`business_semantics: not_evaluated` means successful reading does not establish
unchanged business meaning. Version/risk functions remain a separate DPM
classification layer. This check does not authorize release or implement the
later lifecycle, units and consumer-pin policies.

Conformance uses the same native input: **product writes, canonical reads**.
Canonical policy additionally rejects nullable products for mandatory attributes
and plain `long` for `timestamp-millis`. Other logical types are refused rather
than treated as ordinary type mismatches.

Git input and cache keys retain the pinned Source/commit/path/blob. The wrapper
accepts content plus a source label and performs no file I/O. Legacy inline
`required`/`constraints` fields are not silently translated into Avro: use
`schema.file` with a complete record for compatibility checking. Descriptive
legacy Python helpers remain available.
