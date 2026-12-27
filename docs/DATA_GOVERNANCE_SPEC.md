# Data Governance Specification

[Русская версия](ru/DATA_GOVERNANCE_SPEC.md)

This guide describes the checks DPM can run on a data contract and the decisions its owner and reviewers make. For a first pilot, see [who does what when a contract changes](roles.md).

## Scope and intent

DPM governs **data products as code**. A data product is described by a manifest and
its supporting files, versioned in Git, and changed only through reviewed merge
requests. Governance is enforced at change time (in CI), not at data runtime — DPM
validates the *contract*, it does not read or modify the underlying data.

## Roles

| Role | Responsibility | Where it lives |
|------|----------------|----------------|
| **Owner** | Accountable for the product: definition, SLA, lifecycle. | `metadata.owner` (`team`, `email`, optional `mattermost`, `on_call`) |
| **Steward** | Maintains semantics and lineage day to day. | A member of the owning team; reviews via `CODEOWNERS` |
| **Custodian** | Operates the pipeline/storage that produces the data. | Producer system in `metadata.systems`; runbook owner |
| **Reviewer** | Approves changes to a product. | `CODEOWNERS` for the product directory |

Agree on who reviews each product with the owning team. DPM examples record the reviewer handle in a per-directory `CODEOWNERS` file. Configure the hosting platform's approval rules for the required people and number of approvals. The DPM contract check evaluates the proposed files and version. A passing result alone does not record a person's approval. The DPM repository's own developer pipeline also has an optional CODEOWNERS job. The protected CI template for domain repositories relies on the Git host for required human approvals.

## The governed manifest

Each product has a working directory. The template creates the files below except `CODEOWNERS` and `skills/`. A physical layout is optional. A runbook is required for products tagged `critical` or `tier-1`. All resource paths declared in the manifest must resolve.

- `manifest.yaml` — index: `kind` (`data_product`, default, or `canonical_entity`),
  `spec_version`, `manifest_version`, `status`, `metadata`, references to the files below,
  `lineage`, `changelog`.
- `schema.avsc` — Avro schema (the source of truth for fields). An [ODCS file](odcs.md) can be used instead.
- `semantics.yml`, `sla.yml`, `physical_layout.yml`, `runbook.md`.
- `skills/` — [instructions for AI agents](skills.md).
- `CODEOWNERS` — reviewers for the directory.

## Rules enforced in CI

Validators emit findings at one of three severities: **error** (blocks merge),
**warning** (surfaced, non-blocking) and **info**.

### Structure and versioning
- `spec_version` and `manifest_version` are present; `manifest_version` follows SemVer
  (`version_spec`, `version_manifest`, `version_semver`).
- `status` is one of `draft | active | deprecated | retired`.
- `data_category` is one of `transactional_data | master_data | reference_data | analytical_data`.

### Ownership
- `metadata.name`, `namespace`, `description`, `owner` are filled in (`metadata_required`).
- `owner.team` and `owner.email` are filled in (`owner_required`).
- Tags exist for discoverability (`metadata_tags`, warning).

### Privacy (PII)
- `metadata.pii` is a required boolean (`pii_flag`).
- It must be consistent with the schema: `pii: false` with a field annotated
  `"pii": true` is an error (`pii_conflict`); `pii: true` with no annotated field is a
  warning (`pii_unmarked_fields`).
- **PII annotations are declarative metadata** for downstream systems (masking, access
  control, retention). DPM records and validates them; it does **not** enforce them and
  makes no compliance guarantee. Jurisdiction-specific requirements belong in your own
  downstream pipelines.

### References and lineage
- Referenced `schema` and `sla` files exist (`schema_reference`,
  `schema_exists`, `sla_reference`).
- `lineage` declares upstream and downstream; `lineage.downstream` is a list.
- `changelog` has at least one entry and its latest version matches `manifest_version`.

### Operational files
- The runbook covers where the data runs, incidents and recovery, and contains no `TODO`
  (`runbook_section`, `runbook_unfinished`): an error for critical products, a warning for others.
- Columns in `physical_layout.yml` exist in the schema and partition transforms fit their types
  (`layout_column`, `layout_transform`, `layout_sort`, `layout_table`).
- Skills follow the format and name existing fields and files (`invalid_skill`).

### Critical products
Products tagged `critical` or `tier-1` additionally require an `on_call` link, a
`runbook.md` and at least one declared downstream consumer.

### Canonical model conformance (EDM)
A product may opt in to the Enterprise Data Model by declaring the canonical entities it
represents (`metadata.conforms_to: [{entity: "name@MAJOR", rename: {...}}]`). For each one,
`dpm check` resolves the entity from the canonical registry and requires the
product schema to carry every **mandatory** canonical attribute (the entity's non-nullable
fields), under its physical name, with a compatible, non-nullable type
(`conformance_missing_attribute`, `conformance_type_mismatch`, `conformance_nullable_attribute`).
A product without `conforms_to` is outside the EDM and is not checked. Canonical entities
themselves are manifests with `kind: canonical_entity` — definitions without rows, so the SLA,
lineage and PII rules above do not apply to them. This is conformance to a shared
entity model (DMBOK Enterprise Data Model). Full workflow: [canonical-model.md](canonical-model.md).

## Versioning and change management

- **MAJOR** — breaking change (field removed, type narrowed, a required field added).
- **MINOR** — addition of a nullable field with a supported default that remains readable in both Avro directions.
- **PATCH** — documentation/metadata only.

`dpm release-check` compares two commits, reports the required version and refuses a breaking change inside an existing major.

### A breaking change is a lifecycle, not an in-place edit

A breaking change needs a separate working major and an exact published `predecessor`. Keep the earlier directory available. The data owner decides the migration window and eventual retirement. The producer and steward coordinate the migration and record the decision outside the release gate. The current gate rejects branch deletion and a proposed retirement.

**Who has to migrate, and the deadline.** The migration window is the **data owner's** call —
the owner records the planned end of support as `sunset_date`. The consumer registry records exact published versions for registered consumers. The contract also declares downstream dependencies in `lineage.downstream` and may track outstanding migrations in `deprecation.remaining_consumers`. Use access records and usage metrics to identify additional live consumers.

Criticality guides migration priority. The steward and owner review outstanding consumers at the agreed deadline and record any extension, migration or retirement decision. DPM does not discover live connections or authorize automatic retirement when the critical consumers have moved.

DPM checks the version bump and schema compatibility. Publishing both versions, resolving the
consumer set and running the migration are operational responsibilities of the producer and
the steward — see the steward guide for the procedure.

## Exceptions (waivers)

Teams can document an exception request in the merge request, with its owner, reason and expiry. A note or reviewer approval does not override a failed DPM release check. The candidate must pass the configured gate before it can merge.
