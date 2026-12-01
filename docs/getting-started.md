# Getting Started

## Install

```bash
pip install -e ".[dev]"
```

## Validate a manifest

```bash
dpm validate examples/orders/orders/manifest.yaml
dpm validate --all --base-path examples
dpm governance --all --base-path examples
```

## Create new data product

Create `manifests/inventory/` (replace `inventory` with your entity) and copy these
six files from `templates/` into it:

| Template | Product file |
| --- | --- |
| `manifest-template.yaml` | `manifest.yaml` |
| `schema-template.avsc` | `schema.avsc` |
| `semantics-template.yml` | `semantics.yml` |
| `sla-template.yml` | `sla.yml` |
| `physical_layout-template.yml` | `physical_layout.yml` |
| `runbook-template.md` | `runbook.md` |

Replace the placeholders, set `manifest_version` and fill the owner/contact details.
Use a schema field such as `created_at` for the semantics time references.
If you keep the example `customer_email` field, set `metadata.pii: true`; otherwise
remove it and declare PII according to your actual fields. The starter uses the
[supported Avro profile](avro.md), without enums or UUID validation.

Run both checks against the filled product:

```bash
dpm validate manifests/inventory/manifest.yaml
dpm governance manifests/inventory/manifest.yaml
```

These checks validate local declarations. They do not establish that a version
change is compatible or authorize publication. The existing client GitLab include
provides limited validation, not the full protected release gate; see
[the steward guide](steward-guide.md#step-3-connect-our-checks-cicd).

## Conform to a canonical model (EDM)

If a product publishes a shared business entity, declare it with
`metadata.conforms_to` and check it against the canonical registry:

```bash
dpm validate-conformance --all --base-path examples --registry-path examples/canonical
dpm conformance-impact --base-path examples --registry-path examples/canonical --entity customer --version 1
```

See [canonical-model.md](canonical-model.md) for the full workflow.

These commands select the bundled `examples/` catalogue explicitly. In your own
repository, select its catalogue with `--base-path`; the default is `.` with no
automatic `examples/` fallback. Add `--ref HEAD` to validate a committed snapshot
instead of local files. For two-commit reports and their binding rules, see
[Check results](../README.md#check-results).
