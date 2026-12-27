# Versions, declared meaning and consumer dependencies

[Русская версия](ru/release-policy.md)

`dpm release-check` decides whether a proposed change can be released. It compares two immutable Git commits and combines structure, governance, Avro compatibility, declared measurement meaning, canonical requirements, versions, supported branches and registered consumer pins. The command does not publish anything or inspect databases.

```sh
dpm release-check                     # HEAD against origin/main
dpm release-check --base-ref BASE_COMMIT --head-ref HEAD_COMMIT --output release-report.json
```

Contracts, models and consumer registrations are read from the selected commits, so dirty or deleted working files do not change the result. Published versions come from the remote (`--remote`, default `origin`) in a disposable clone. A remote without a started history is refused rather than treated as a first release. `--published-repo` selects an already prepared history instead, for example inside the protected gate.

The directories come from `dpm.yaml`. A change that moves them is refused with `layout_changed`, because contracts could otherwise leave the check unnoticed.

Keep one working directory per supported major, for example `contracts/orders/v1/`. PATCH and MINOR edit that directory; past releases need no copied folders.

The base/head pair identifies the proposed changes and consumer transitions. Version checks compare HEAD against the **last published release of each major**, including accumulated unpublished changes before the base. Candidates comprise touched branches plus pending changes to already published branches. Untouched never-published drafts are excluded.

The intended sequence is: edit the working contract; run `release-check` and read `suggested_version`; confirm the number in `manifest_version`; merge; [publish](#publish-accepted-versions); then migrate consumer pins. A candidate is not a published version and cannot be pinned by a consumer.

## Version rules

| Change | Requirement within a supported major |
| --- | --- |
| Metadata, documentation, editorial SLA changes, a valid default time hint, or declared resource filename | PATCH |
| Stronger supported SLA promise | MINOR |
| Weaker or removed supported SLA promise | Separate major branch |
| New nullable field with a supported default, compatible in both Avro directions | MINOR |
| Removed/required field, incompatible reading, changed existing default or known meaning | Separate major branch |
| Version bookkeeping alone | Rejected |
| Unchanged snapshots | Recheck only; no new release |
| Move the whole directory without changing bundle-relative paths or bytes | No release |

A new major declares `predecessor: {product: orders/orders, version: 1.0.0}`. It must resolve to an exact published lower major, which must remain supported in the working catalogue. Its original bundle stays readable at the published commit/path, even after a working directory moves. New minor and major versions reset lower components. Full SemVer identifiers are preserved in release IDs and pins; precedence ignores build metadata. Equal-precedence latest releases are ambiguous and rejected. A build suffix alone is not a version increase. Branch removal, automatic retirement and rewriting released versions are rejected. A new product can have a first release without a predecessor; simultaneous first branches have no proven ordering.

The resource inventory includes schema, semantics, SLA, runbook, physical layout and skill files. Physical-layout content is included in the diff and digest. DPM compares only the declared Iceberg table, as described below.

`spec_version: "1.0.0"` describes the manifest format. `manifest_version` identifies a contract release. `semantics.version` describes a separate metadata format.

## Iceberg tables

When `physical_layout.yml` names an Iceberg table, `release-check` also decides whether that table can follow the schema change:

```yaml
iceberg:
  format_version: 2
  namespace: ["lake"]
  table: "orders"
```

Avro readers and an existing table have different rules. The check applies when the previous and the new version write to the same table.

| Change | Existing table |
| --- | --- |
| `int` → `long`, `float` → `double`, larger decimal precision with the same scale | Allowed |
| Any other type change, including another decimal scale | Refused |
| New optional column with a `null` default | Allowed |
| New column with a non-null default | Refused for format versions 1 and 2: older rows would read `null`. Allowed for version 3 |
| New required column without a default; optional column becomes required | Refused |
| Removed or renamed column | Refused: the supported version still reads it |

A refusal has the code `table_cannot_follow`. For a new major, name a separate table, for example `orders_v2`; the old table then stays unchanged for its readers. These rules follow the [Iceberg specification](https://iceberg.apache.org/spec/#schema-evolution). Columns are matched by name, as sinks usually do. Even an allowed table change can break Avro readers, so both checks must pass.

The check reads declarations and does not connect to a catalog. It does not verify what your engine supports; support for format version 3 defaults differs between engines. `dpm check` also refuses decimals with more than 38 digits for an Iceberg table.

## Declared SLA changes

The narrow `dpm-sla-v1` profile compares YAML `.yml`/`.yaml` SLA resources from
the published predecessor and candidate. It does not measure actual service or
interpret promises written in prose. No new marker is required in existing SLA
files. A legacy `version` field is preserved as opaque content, not a provider
version or an instruction to select another parser; changing it is unsupported.

| Promise | Stronger (MINOR) | Weaker (separate major) |
| --- | --- | --- |
| `freshness.max_age` | Lower maximum age | Higher maximum age |
| `availability.target` | Higher availability percentage | Lower percentage |
| `retention.prod.duration` | Longer minimum availability of retained production data | Shorter period |

Adding a supported promise requires MINOR; removing one requires a separate
major. Improvements never compensate for weakening another promise. Known
weakening can be released in a new major alongside the supported old one;
unknown or ambiguous changes cannot receive automatic approval even there.
Retention here is a consumer-facing minimum in this profile, not a legal
retention decision or permission to disregard privacy/erasure obligations.

Values must load as YAML strings; quote them in source for clarity. Percentages
use decimal notation followed by `%`, between `0%` and `100%` inclusive, with no
sign, exponent, whitespace or leading zeros. Durations use the positive subset
`P[nY][nM][nD][T[nH][nM][nS]]`: at least one component, a time component after
`T`, and fractional digits only for seconds. Zero durations, signs and weeks are
unsupported. Each value is at most 128 ASCII characters. Numeric comparison is
exact: `PT60M` equals `PT1H`, and `P12M` equals `P1Y`.

Calendar months stay distinct from fixed days. The small comparator uses the
four reference dates described by [W3C duration ordering](https://www.w3.org/TR/xmlschema11-2/#duration);
this is a limited DPM profile, not full XSD/ISO conformance. `P7Y` to `P1D` is
weaker, while `P1M` versus `P30D` returns `cannot_validate/duration_unordered`.
Equality requires identical normalized months and seconds; other cases with
equal anchor results also remain unordered.

Comments, mapping order, equivalent supported values and a relative filename
change can remain PATCH. The only editable descriptive values are strings at
`description`, `retention.prod.reason`, and
`escalation.level_[1-3].{team,mattermost,email}`. Arbitrary nested descriptions or
container contents are not editorial exceptions. Empty grouping maps for these
paths carry no separate promise. The complete remaining document is compared
with exact types/numbers and sequence order preserved. Changes to timestamp
fields, schedules, maintenance, response time, alert thresholds, privacy rules
or other unknown conditions return `cannot_validate`; unchanged conditions may
stay in the file. Renaming a file does not hide its other changes.

Structured SLA uses a strict YAML subset: unique string keys, no aliases, merge
keys, cycles, non-finite values or unsupported YAML types; nesting is limited to
32 levels. Existing files outside this subset require deliberate migration;
published history is not rewritten. Non-YAML SLA is opaque: unchanged bytes and
byte-identical renames remain usable, but edited text or a format transition is
not automatically classified. A first release validates supported values without
claiming compatibility with a predecessor. Canonical entities without SLA remain
exempt; a data product still requires its SLA resource.

Reports include `sla.profile`, `status`, `changes`, `minimum_bump`, `reasons` and source
bindings. An unclassified SLA gets no suggested safe version. Full checks also
validate unchanged current and registered historical contracts through each
contract's own immutable source. A pin's invalid SLA cannot be hidden by fixing
the working file. Removing a required data-product SLA must be fixed before a
version can be recommended.

## Declared measurement meaning

Legacy semantics format `"1.0"` remains readable; missing measurements mean `unknown`, with no assumed currency or unit. Format `"1.1"` adds:

```yaml
version: "1.1"
measurements:
  total_amount:
    unit: currency
    scale: "1"
    currency_field: currency
```

`scale` is the positive decimal value of one stored unit in major currency units: `"1"` for rubles, `"0.01"` for kopecks when the record's currency is RUB. The currency is supplied by the named string field; the checker does not read or verify its values. Other quantities need only `unit` and `scale`:

| `unit` | `scale: "1"` means | Example |
| --- | --- | --- |
| `count` | one item | dozens: `"12"` |
| `mass` | one kilogram | grams: `"0.001"` |
| `ratio` | the whole, 1 = 100% | percent: `"0.01"` |
| `duration` | one second | minutes: `"60"` |

Amount, currency, time-basis and default-time-field references must exist with supported types. Amounts may be `int`, `long`, `float`, `double` or `decimal`. Time fields use Avro `long` with `logicalType: timestamp-millis` or `timestamp-micros`, including the supported nullable form. The string `"none"` explicitly means no time field.

Changing only `ai_hints.default_time_field` to another valid timestamp (for example, from order placement to payment) requires PATCH. Consumers that calculate by the declared time axis use `interpretation.time_basis`. Changing that axis requires a separate major, even when both fields have the same Avro type.

Known unit/scale/currency, time basis and grain changes require a separate major. Known meaning cannot silently disappear from a retained field. Explicit removal of a field together with its measurement is allowed in a separate major, while required corporate fields still cannot be removed. Cross-major field correspondence follows identical names or explicit, unambiguous canonical mappings; an ambiguous rename is not treated as a proven removal. Free-text descriptions are not interpreted as proof of equivalent meaning.

For old unknown measurements, an owner can add an exact-base declaration in the **new** release:

```yaml
semantic_confirmation:
  from: {product: orders/orders, version: 1.0.0}
  rationale: "Owner confirms the previous unit; no observations are claimed"
  previous_measurements:
    total_amount: {unit: currency, scale: "1", currency_field: currency}
```

The declared old measurements must match the new normalized measurements. If old grain/time basis was unknown too, `previous_interpretation` must confirm those values. The report says `confirmed_by_declaration`, never observed data. Confirmation cannot override a known change or a corporate requirement. Existing published files remain unchanged.

Company requirements live in `dpm-policy.yaml` in the root of the contracts repository. The path is fixed, so a job option cannot point the check at another file. Without the file there are no company requirements; a malformed file returns `cannot_validate`.

```yaml
version: "1.0"
id: acme-release-v1
products:
  orders/orders:
    entity: order@1
    measurements:                 # optional; canonical attribute names
      total_amount: {unit: currency, scale: "1", currency_field: currency}
```

Here every version of `orders/orders` must keep `order@1` and its amount in major currency units. A change has to satisfy the policy of **both** commits. A merge request therefore cannot relax the rules it is checked by: relax the policy in one merge request and use the new freedom in the next. A stricter rule that an already released contract violates is refused before merge. Protect the file with a required reviewer. The report records both policy digests and whether the policy changed. Contracts map canonical names to their own fields through `conforms_to[].rename`; invalid or noninjective renames fail. See the [demo policy](../demo/dpm-policy.yaml).

## Publish accepted versions

`dpm publish` turns the current commit of the protected branch into release tags. It plans everything in a disposable clone and, with `--push`, submits the tags and the journal entry as one atomic push. Without `--push` nothing changes.

```sh
dpm publish --init --push   # once per repository: start the history
dpm publish                 # show what would be released
dpm publish --push          # after each accepted merge; safe to retry
```

Declare a nonstandard layout in `dpm.yaml` in the repository root. These are the defaults:

```yaml
version: "1.0"
contracts: contracts
models: models
consumers: consumers.yml
```

The paths are recorded when the history starts, and a later change is refused. Contracts already present at that moment are released with their next version change. The hosting platform decides who may publish: allow only the publishing job to push the `dpm-published` branch and `dpm/releases/*` tags. The [protected GitLab gate](ci-gitlab.md) additionally verifies the exact transaction on the server.

## Releases and registered consumers

Published releases use annotated Git tags under `refs/tags/dpm/releases/<kind>/<namespace>/<name>/<version>`. A tag directly targets the source commit and contains a JSON `dpm-release-v1` descriptor: exact release identity, full `source_commit`, repository-relative `manifest_path`, bundle digest, bundle-relative file digests, and `canonical_registry`. For a provider with canonical dependencies, that last field freezes `{source_commit, root, tree_oid}` from the same commit. Only the canonical definitions actually referenced by the provider become historical dependencies; standalone canonical tags are not required before a provider's first release. Historical semantic comparison reads the original snapshot; current conformance separately uses the selected HEAD registry.

The read-only checker returns `candidate_releases` descriptors after a successful full check. It creates no tags and changes no versions. The selected history must contain complete objects; shallow repositories, lightweight release tags, malformed descriptors, conflicting exact canonical snapshots and missing objects are rejected. This first profile limits the namespace to 1,024 releases and each descriptor to 64 KiB. It accepts unsigned JSON tag messages; signing and publisher integration remain deployment work.

`--published-repo` is an explicit **local trust selection**, not evidence of a trusted remote or protected tags. The report binds the selected repository, frozen ref inventory digest, tag/commit IDs and content-validation state. Ref creation, deletion or movement during validation invalidates approval. Detecting unauthorized changes between separate runs requires trusted provenance and ref protection in the hosting platform. Never authorize release from an MR-controlled replacement repository.

The consumer registry pins exact full versions, without ranges or `latest`:

```yaml
version: "1.0"
consumers:
  - id: reporting
    product: orders/orders
    version: 1.0.0
    team: analytics
    contact: analytics@example.com
    criticality: critical
```

Each stable consumer ID pins one product. A version transition preserves the ID and product; deleting a previous registration is not a supported migration. Every pin resolves through published history, never a proposed candidate. Reports contain both commit revisions, registry digests, resolved bundle digests and old/new pins. Historical source commit/path and contents are fixed by the descriptor; the working path may move independently.

Full checks need an explicitly selected published repository and consumer registrations in both snapshots. A selected complete repository with no reserved release tags is known empty history; omitting the repository is unknown history. A missing consumer file is unknown, not empty. Create the file with `consumers: []` before the first release. Confirmations describe published predecessor field names and types, even when v2 renames them; an unresolvable old/new measurement correspondence is rejected.

Register the consumers whose work must not break, not every reader. If a product
has no registered consumers, its versions can still be released and the report warns
with `no_registered_consumers`. Other readers may exist, so the version rules stay
the same: an incompatible change needs a separate major. Registered consumers keep
their exact version until each of them migrates. The registry file must exist in both
compared commits; a missing file, missing history or a lost pin remains an error.

The release result keeps all-major `consumers.registered` / `base` for the migration
overview and separate `branch_registered` / `branch_base` for the affected major.
Use the branch lists for notifications. `passed` concerns the declared registry, not
discovery of runtime consumers.
`context_sufficient` records whether the product-context requirement was met.
Canonical impact is computed only for exact referenced entity majors. When a product
and its canonical dependency both change, the assessment retains its own
`minimum_bump` and adds `canonical_entities`, `canonical_minimum_bump` and individual
`canonical_changes`; the canonical level is not an automatic provider version bump.

`lineage.downstream` does not substitute for exact pins. Registry-only transitions
do not bump or rewrite the provider; no-op and migration reports explicitly
distinguish their permissions.

The fixtures in [demo](../demo/README.md) declare reporting on v1 and customer service on v2. They do not launch those applications. Binary compatibility tests use small synthetic records in memory, with no database access.
