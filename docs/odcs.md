# Working with ODCS

[Русская версия](ru/odcs.md)

The [Open Data Contract Standard](https://bitol.io/odcs/) (ODCS) is a YAML format for data contracts. DPM can write a contract as ODCS 3.2.0 and can use an ODCS file as the schema of a contract. Nobody has to maintain the same fields in two places.

| Your source of truth | What to do |
| --- | --- |
| `schema.avsc`, for example for Kafka | Keep it. Export ODCS for catalogs and other tools |
| An existing ODCS contract | Reference it from `manifest.yaml`; DPM reads its schema directly |

## Export

```bash
dpm export odcs contracts/warehouse/stock/v1 --output stock.odcs.yaml
dpm export odcs contracts/warehouse/stock/v1 --ref COMMIT   # an exact version, to standard output
```

| DPM | ODCS |
| --- | --- |
| Fields, nested records, arrays, maps, enums | `schema[].properties` with `logicalType`, `physicalType`, `required` |
| Grain, unit, scale, time basis | `dataGranularityDescription` and custom properties |
| `freshness.max_age`, `availability.target`, `retention.prod.duration` | `slaProperties`: `latency`, `availability`, `retention` |
| Typical questions, aggregation notes | `context` |
| Owner | `team`, `support` |
| `conforms_to`, predecessor | custom properties |

Lineage, the runbook, the physical layout and other SLA conditions are not exported. A decimal stored as Avro `fixed` is refused.

ODCS has no field for some Avro details, such as a full record name or a non-null default. These become custom properties with `vendor: dpm`. An exported schema therefore reads back as the same Avro record.

## Use an ODCS schema

```yaml
schema:
  file: "./contract.odcs.yaml"
  format: "odcs"
  object: "orders"   # only when the file describes several objects
```

DPM derives a strict Avro record and applies the usual [compatibility](avro.md), meaning and [release](release-policy.md) rules. It reads ODCS 3.0 to 3.2. Only the schema comes from this file: version, semantics, SLA and owner stay in the DPM files. ODCS quality rules are not executed.

- A property is optional unless `required: true`, as in the standard. This also applies to array items and map values.
- An amount needs `physicalType: decimal(18,2)`. A plain `number` without a precision or `format: f32`/`f64` is refused.
- An `integer` without a format or a known physical type is 32-bit, the default in ODCS.
- Timestamps are in UTC. `timezone: false` and types without a time zone are refused.
- `enum` works for strings of letters, digits and underscores.
- Changing a declared limit, such as `maxLength`, needs a separate major version, because readers may rely on it.
- `vector`, maps with other key types and properties without `logicalType` are refused.

DPM reads the parts it needs and does not validate the whole file against the standard. Run `datacontract lint` or the official JSON Schema for that.
