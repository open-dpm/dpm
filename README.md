# DPM — Data Product Manifest

[![CI](https://github.com/open-dpm/dpm/actions/workflows/ci.yml/badge.svg)](https://github.com/open-dpm/dpm/actions/workflows/ci.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Release](https://img.shields.io/github/v/release/open-dpm/dpm)](https://github.com/open-dpm/dpm/releases)
[![Telegram](https://img.shields.io/badge/Telegram-chat-26A5E4?logo=telegram&logoColor=white)](https://t.me/opendpm)

**DPM** is an open-source toolkit that treats **data products as code**: their schema, semantics, SLA, ownership and lineage live as versioned files in Git and are validated in CI on every change.

## Why DPM?

Suppose the orders team starts sending amounts in kopecks. Finance still reads each number as rubles. A file can pass a schema check while the report shows 20,000 rubles for two orders worth 200. With DPM, the teams record the unit in the contract. A configured GitLab check flags a proposed change that conflicts with their shared definition before it reaches the main branch.

| Real GitLab demo | English | Russian |
| --- | --- | --- |
| Add a delivery note and find the right contract version | [Watch in English](https://github.com/open-dpm/dpm/releases/download/v0.3.1/orders-mr-desktop-en.mp4) | [Watch in Russian](https://github.com/open-dpm/dpm/releases/download/v0.3.1/orders-mr-desktop-ru.mp4) |
| See why reporting could turn 200 rubles into 20,000 | [Watch in English](https://github.com/open-dpm/dpm/releases/download/v0.3.1/orders-rubles-kopecks-en.mp4) | [Watch in Russian](https://github.com/open-dpm/dpm/releases/download/v0.3.1/orders-rubles-kopecks-ru.mp4) |

For a pilot, pick one change to a field and invite a team that reads it. [See who does what](docs/roles.md), [try the orders demo](docs/demo/orders.md) or [discuss your use case with the project](https://t.me/opendpm).

## A breaking change — with and without DPM

Say a producer removes the `email` field (or changes `amount` from `int` to `string`):

- **Without DPM** — the merge goes in, the new schema ships, and consumers find out in production when their dashboards and jobs break.
- **With the configured GitLab gate**, the producer proposes the change in a merge request. An incompatible change within the current major is refused. The producer can propose a separate major that meets the canonical requirements while keeping the previous major available. Each registered consumer can then choose when to migrate.

## How it works

Every change to a data product goes through a merge request where DPM, in CI:

- checks the manifest is complete and well-formed (schema, metadata, ownership);
- validates governance requirements;
- detects **breaking schema changes** and enforces the matching SemVer bump;
- when a product opts in via `conforms_to`, checks it **conforms to the canonical / enterprise data model** (carries every mandatory attribute of the declared entity).

```mermaid
flowchart TD
    P["Producer changes a data product"] --> MR["Merge Request"]
    MR --> CI{"DPM checks in CI"}
    CI -->|"invalid, incomplete, or non-conformant"| RED["Pipeline blocked — fix and retry"]
    CI -->|"both Avro reading pairs compatible"| OK["Schema check passed"]
    CI -->|"incompatible within current major"| BR["Propose a separate major<br/>and retain the previous version"]
    BR --> DEP["After publication, consumers<br/>can change their registered version"]
    DEP --> RET["Owner reviews remaining consumers<br/>and decides on continued support"]
```

The configured checks evaluate proposed contract changes. Product owners coordinate actual consumer migrations and decide when support for a version can end.

## Check results

Validation and change-report commands distinguish a completed result (`passed` or `failed`) from an input failure
(`cannot_validate`). Invalid Git refs, unreadable resources and malformed YAML/JSON
produce a nonzero exit and a diagnostic containing the source, stage and cause.
When a JSON output path is provided, the failed-check report replaces any previous
success report if the path is writable. Treat a report-write failure as a failed
run; do not reuse an older output file. Version and impact commands reject
`cannot_validate` upstream reports. Python readers raise `dpm.lib.inputs.InputError`.

Git comparisons read both commits, including their declared resources, without
reading the working copy. `--base-path` selects the catalogue directly (default
`.`); this toolkit repository uses `--base-path examples` to exclude templates.
`--registry-path` selects canonical declarations in the same commit. Paths and
schema filenames can vary; resource paths stay inside each manifest's directory.
Symlinks, submodules, absolute resource paths and parent-directory escapes are
rejected. A missing or malformed selected input produces `cannot_validate`.

Contracts match by `namespace/name`, kind and major version, so moving a directory
preserves identity. Flat directories and `vN/` directories are supported; `vN`
must match the declared major. Only one full SemVer release may represent a branch
in each commit. Duplicate branches are errors. An identity or major change appears
as a removal and an addition; no predecessor is guessed.

```bash
dpm breaking-changes --base-ref main --head-ref HEAD \
  --base-path examples --registry-path examples/canonical --output changes.json
dpm suggest-version --breaking-changes-file changes.json --published-repo /path/to/published.git
dpm validate-conformance --all --ref HEAD \
  --base-path examples --registry-path examples/canonical
```

Git reports bind the resolved base/head commits and both roots. Version and impact
consumers inherit this selection and reject mismatches. An unbound legacy report
is accepted only by explicit `--local --manifest PATH` in version suggestion and
impact analysis. Git version checks, suggestions and impact analysis now recompute
the common release decision, including first releases, explicit predecessors and
branch removal. Version checks use the last published Git snapshot per major,
with an explicit `--published-repo`. PATCH/MINOR edit one working directory;
historical releases need no copied folders. Exact consumer dependencies resolve
through published descriptors and a consumer registry; missing registrations mean
unknown impact. Candidates cannot be pinned before publication.
Single-snapshot validation and graph commands accept `--ref`; without it they read
local files. Avro uses the pinned native engine and the explicit
[supported profile](docs/avro.md), with both reader/writer directions reported.
`check-release` combines version, declared meaning and dependency policy with these
native checks. See [local release policy](docs/release-policy.md) for its scope.

## Security and privacy

Privacy and access are part of the manifest, not an afterthought:

- **Per-field PII flags.** Every schema field can be marked `pii: true`. DPM checks that the product's `metadata.pii` flag stays consistent with the fields marked PII in the schema — a mismatch fails the pipeline — so the privacy picture can't silently drift and is reviewed in the same merge request as the schema.
- **Access posture in the manifest.** The manifest documents how data is produced and accessed — for example, ingestion over **mTLS with certificate CN pinning** at your API gateway, so the right producer writes to the right place. DPM versions and reviews these declarations; enforcing them at runtime is your platform's job.

## Conformance to a canonical model (EDM)

Beyond each product's own contract, DPM can tie products to a shared **Enterprise Data Model**: a central, versioned registry defines each business entity (Customer, Account, …) and its mandatory attributes. A data product that *publishes* such an entity opts in:

```yaml
metadata:
  conforms_to:
    - entity: "order@1"                     # pin the MAJOR version
      rename: { created_at: "placed_at" }   # only where field names differ
```

CI then fails if the product's schema is missing a mandatory canonical attribute, or its type is incompatible or nullable. A product without `conforms_to` is outside the EDM and is not checked. This is conformance to a shared entity model (the DMBOK Enterprise Data Model) — distinct from foreign keys between rows. See [docs/canonical-model.md](docs/canonical-model.md).

## The conformance graph

`dpm graph` turns the manifests into a picture (Mermaid or JSON) — this is where a shared model earns its keep. Below, three order channels from different domains all conform to the same canonical `order@1`, each with its own physical field name, while a product outside the model sits unattached:

```mermaid
graph LR
  o["order@1<br/>canonical · active"]
  c["customer@2<br/>canonical · active"]
  web["orders/orders"]
  pos["orders/pos_orders"]
  mkt["partners/marketplace_orders"]
  prof["customers/customer_profiles"]
  loy["loyalty/members"]
  camp["marketing/campaigns"]
  web -->|"created_at→placed_at"| o
  pos -->|"conforms_to"| o
  mkt -->|"created_at→ordered_at"| o
  prof -->|"conforms_to"| c
  loy -->|"conforms_to"| c
  classDef entity fill:#dbeafe,stroke:#1e40af,color:#1e3a8a;
  classDef product fill:#dcfce7,stroke:#166534,color:#14532d;
  classDef outside fill:#f3f4f6,stroke:#6b7280,color:#374151,stroke-dasharray:4;
  class o entity;
  class c entity;
  class web product;
  class pos product;
  class mkt product;
  class prof product;
  class loy product;
  class camp outside;
```

```bash
dpm graph --base-path examples --registry-path examples/canonical
dpm graph --base-path examples --registry-path examples/canonical --format json
```

The full catalog graph — deprecated entities, entities with no conformer, and every product — is in [docs/visualization.md](docs/visualization.md).

## Quickstart

```bash
git clone https://github.com/open-dpm/dpm.git
cd dpm
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Validate example manifest
dpm validate examples/orders/orders/manifest.yaml

# Run tests
pytest
```

## What is in a manifest?

The bundled order contract is in `examples/orders/orders/`. A catalogue can use other directory layouts and resource filenames.

```text
examples/orders/orders/
├── manifest.yaml          # Main index: metadata, version, links
├── schema.avsc            # Avro schema
├── semantics.yml          # Business meaning, AI/RAG hints
├── sla.yml                # Freshness, availability, retention
└── CODEOWNERS             # Review ownership
```

The [starter bundle](docs/getting-started.md#create-new-data-product) also includes a physical layout and an operations runbook.

## CLI

| Command | Description |
|---------|-------------|
| `dpm validate` | Validate manifest structure and references |
| `dpm governance` | Check governance requirements (owner, SLA, PII) |
| `dpm breaking-changes` | Detect breaking schema changes in git diff |
| `dpm suggest-version` | Suggest a SemVer bump |
| `dpm check-version` | Check the proposed version |
| `dpm check-release` | Evaluate the contract against published history and registered consumers |
| `dpm analyze-impact` | Report affected consumers and canonical dependencies |
| `dpm validate-conformance` | Check products conform to canonical entities (EDM) |
| `dpm conformance-impact` | List products conforming to an `entity@major` |
| `dpm graph` | Render the conformance graph (products ↔ canonical entities) as Mermaid/JSON |

The rules these commands enforce are documented in [docs/DATA_GOVERNANCE_SPEC.md](docs/DATA_GOVERNANCE_SPEC.md).
Connecting contracts to a canonical / Enterprise Data Model is described in [docs/canonical-model.md](docs/canonical-model.md).
Visualizing that model is described in [docs/visualization.md](docs/visualization.md).

### Migrating existing manifests

The `quality_rules` section, its rules-file format and `dpm validate-rules` command
have been removed. Remove the section and delete its rules file. Both `dpm validate`
and `dpm governance` reject the old field, including null or empty values, for data
products and canonical entities. No replacement quality declaration or adapter is provided.

## CI integration

- **GitLab CI** (recommended for corporate/self-hosted): see [docs/ci-gitlab.md](docs/ci-gitlab.md)
- **GitHub Actions** (public repo): see [docs/ci-github.md](docs/ci-github.md)

For protected GitLab publication, the platform team installs the gate and pins the reviewed CI configuration in a separately controlled project.

## Guides

- [docs/gitlab-setup.md](docs/gitlab-setup.md) — mirror DPM into your own GitLab and pull updates
- [docs/steward-guide.md](docs/steward-guide.md) — set up a business-domain manifest repository

## Create a new manifest

```bash
product=examples/my_domain/my_product
mkdir -p "$product"
for template in templates/*-template.*; do
  name=${template##*/}
  cp "$template" "$product/${name/-template/}"
done
```

Fill the placeholders and owner details in the six copied files, then run `dpm validate examples/my_domain/my_product/manifest.yaml`. For per-directory review, add a `CODEOWNERS` file beside the manifest and replace the [template’s](templates/CODEOWNERS) example team with the actual reviewer. Configure required approvals on your Git host. See the [getting-started guide](docs/getting-started.md) for the required values.

## DPM vs data contracts (ODCS)

A "data contract" — as captured by the [Open Data Contract Standard (ODCS)](https://github.com/bitol-io/open-data-contract-standard) — describes the interface between a producer and its consumers. DPM versions the schema, declared business semantics, SLA, ownership and related product documentation. The configured release checks evaluate version changes and supported governance rules in CI. Operational adoption and retirement are decisions for the participating teams.

| Concept | ODCS | DPM |
|---------|------|-----|
| Schema | `schema` | `schema.avsc` (Avro) |
| SLA | `slaProperties` | `sla.yml` |
| Ownership | `team` / roles | `metadata.owner` + `CODEOWNERS` |
| Versioning | `version` | `manifest_version` (SemVer) + breaking-change detection |
| Business semantics | — | `semantics.yml` |
| Physical layout | — | `physical_layout.yml` |
| Operational runbook | — | `runbook.md` |
| Canonical / enterprise model conformance | — | `conforms_to` + `dpm validate-conformance` |

## License

DPM is dual-licensed:

- **GNU AGPL-3.0-or-later** for open-source use — see [LICENSE](LICENSE). You may use, modify
  and run it freely, including commercially, as long as you honour the AGPL (publish the source
  of modified versions, including when offered over a network).
- A **commercial license** for organizations that cannot accept the AGPL terms (e.g. embedding
  in a closed product or running a closed managed service) — see [COMMERCIAL-LICENSE.md](COMMERCIAL-LICENSE.md).

Running the `dpm` CLI to validate your own manifests does not make your data a derivative work
and needs no commercial license.

Contributions are accepted under the [Contributor License Agreement](CLA.md).

## Roadmap

See [CHANGELOG.md](CHANGELOG.md). The [local GitLab integration](dev/gitlab-local/README.md)
exercises protected merge and automatic publication. The [orders demo](demo/README.md)
exercises separate v1/v2 releases, exact consumer registrations and binary Avro reads.
