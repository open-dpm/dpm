# Getting Started

## Install

You need Git and Python 3.11 or newer. From a terminal, download the release and install it in a virtual environment. Keep the repository open for the examples below.

```bash
git clone --branch v0.3.1 https://github.com/open-dpm/dpm.git
cd dpm
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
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

The six templates provide a starting point. A physical layout is optional. A runbook is required for products tagged `critical` or `tier-1`. When leaving out an optional file, remove its reference from the manifest.

Replace the placeholders, set `manifest_version` and fill the owner/contact details. Agree on a reviewer. If your team uses DPM’s per-directory ownership convention, add a `CODEOWNERS` file next to the manifest with `* @your-team`, replacing the example handle. For required approvals, ask the platform team to configure the hosting platform’s approval rules.
For time references, use a declared Avro `long` with `logicalType: timestamp-millis`, such as `created_at`, or the explicit string `"none"`.
If you keep the example `customer_email` field, set `metadata.pii: true`; otherwise
remove it and declare PII according to your actual fields. The starter uses the
[supported Avro profile](avro.md), without enums or UUID validation.

Run both checks against the filled product:

```bash
dpm validate manifests/inventory/manifest.yaml
dpm governance manifests/inventory/manifest.yaml
```

These commands check the files in your working directory. For a protected GitLab project, the platform team configures the merge gate and the publisher. The merge request shows the compatibility and version decision. After an accepted merge, the publisher records the exact contract version in Git. See the [GitLab integration guide](ci-gitlab.md).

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
