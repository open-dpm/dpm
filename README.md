# DPM — Data Product Manifest

**English** · [Русский](docs/ru/README.md)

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

`dpm check` and `dpm release-check` distinguish a completed result (`passed` or `failed`) from an input that could not be evaluated (`cannot_validate`, `unsupported`). Anything except `passed` exits with a nonzero code. With `--output report.json`, a failed run replaces an earlier successful report.

`dpm release-check` compares two Git commits and never reads the working copy. It resolves earlier versions and registered consumers through the published history on the remote. Without a started or intact history it refuses to decide.

Contracts match by `namespace/name`, kind and major version, so moving a directory preserves identity. Directory layouts and schema filenames are free; `vN/` must match the declared major. Symlinks, submodules and paths that leave the manifest's directory are rejected.

See [the release rules](docs/release-policy.md) and [the supported Avro profile](docs/avro.md).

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
dpm graph --contracts examples --models examples/canonical
dpm graph --contracts examples --models examples/canonical --format json
```

The full catalog graph — deprecated entities, entities with no conformer, and every product — is in [docs/visualization.md](docs/visualization.md).

## Quickstart

```bash
git clone https://github.com/open-dpm/dpm.git
cd dpm
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Check the example contracts
dpm check --contracts examples --models examples/canonical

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
├── skills/                # Instructions for AI agents that use the data
└── CODEOWNERS             # Review ownership
```

`dpm init` creates the same files for a new contract, plus a physical layout and an operations runbook.

## CLI

| Command | Description |
|---------|-------------|
| `dpm init` | Create the repository layout, a new contract or a canonical model |
| `dpm check` | Check structure, governance, SLA and conformance to canonical models |
| `dpm release-check` | Decide whether a change can be released: version, compatibility, meaning, SLA, consumers |
| `dpm publish` | Record accepted versions as release tags (dry run without `--push`) |
| `dpm export odcs` | Write a contract as an Open Data Contract Standard document |
| `dpm context` | Describe one contract for an AI agent or a new reader, in one file |
| `dpm graph` | Render products and canonical models as Mermaid or JSON |

DPM reads the directory layout from [`dpm.yaml`](docs/release-policy.md#publish-accepted-versions) and company requirements from [`dpm-policy.yaml`](docs/release-policy.md#declared-measurement-meaning).

The rules these commands enforce are documented in [docs/DATA_GOVERNANCE_SPEC.md](docs/DATA_GOVERNANCE_SPEC.md).
Connecting contracts to a canonical / Enterprise Data Model is described in [docs/canonical-model.md](docs/canonical-model.md).
Visualizing that model is described in [docs/visualization.md](docs/visualization.md).

### Migrating from 0.3

| 0.3 command | 0.4 |
|---------|-----|
| `validate`, `governance`, `validate-conformance` | `check` |
| `check-release`, `check-version`, `breaking-changes` | `release-check` |
| `suggest-version` | `contracts[].suggested_version` in the `release-check` report |
| `analyze-impact` | `contracts[].consumers` and `affected_conformers[].consumers` in the same report |
| `conformance-impact` | `graph --format json` |

The options are now `--contracts` (was `--base-path`), `--models` (was `--registry-path`), `--consumers` (was `--consumer-registry`) and `--output` everywhere. Defaults come from `dpm.yaml`.

The `quality_rules` section is no longer supported. Remove it and delete its rules file; `dpm check` rejects the old field, including null or empty values.

## CI integration

- **GitLab CI** (recommended for corporate/self-hosted): ready Docker jobs, no changes on the GitLab server; see [docs/ci-gitlab.md](docs/ci-gitlab.md)
- **GitHub Actions** (public repo): see [docs/ci-github.md](docs/ci-github.md)

When project Maintainers must not be able to bypass the check, the platform team installs the server-side gate and pins the reviewed CI configuration in a separately controlled project.

## Guides

- [docs/gitlab-setup.md](docs/gitlab-setup.md) — mirror DPM into your own GitLab and pull updates
- [docs/install.md](docs/install.md) — install DPM in GitLab without internet access
- [docs/pilot.md](docs/pilot.md) — plan a pilot
- [docs/steward-guide.md](docs/steward-guide.md) — set up a business-domain manifest repository

## Create a new contract

```bash
cd my-contracts        # your own Git repository
dpm init               # dpm.yaml, dpm-policy.yaml, consumers.yml
dpm init warehouse/stock --team warehouse --email stock@example.com
dpm check
```

Existing files are never overwritten. Continue with the [getting-started guide](docs/getting-started.md).

## AI agents

A contract can carry [Agent Skills](https://agentskills.io): instructions that belong to an exact version of the data. DPM checks that the fields and files they use still exist. `dpm context` puts the schema, meaning, limitations and runbook into one file for any model, including one inside a closed network. See [Skills and context for AI agents](docs/skills.md).

## DPM and ODCS

The [Open Data Contract Standard (ODCS)](https://github.com/bitol-io/open-data-contract-standard) describes a contract in one YAML format. DPM checks how contracts change and who is affected. The two work together: DPM [exports ODCS 3.2.0 and accepts ODCS schemas](docs/odcs.md).

| Question | ODCS 3.2 describes | DPM adds |
|---------|------|-----|
| Structure | `schema` with logical and physical types | Avro reader/writer checks in both directions |
| Meaning | `businessName`, `synonyms`, `context` | Declared unit, scale and time basis, compared between versions |
| Shared model | Links to definitions | `conforms_to` checked against a canonical model |
| Service level | `slaProperties` | Refusal of a weakened promise inside a major version |
| Versions | `version` | The required version, computed from the published history |
| Consumers | — | Registered consumers pinned to exact versions |
| Operations | Support channels | Runbook, physical layout and agent skills, checked against the schema |
| Storage | `servers`, `physicalName`, partitioning | Whether an Iceberg table can follow the change |

ODCS also covers things DPM does not: data quality rules, prices, roles and connection details. This table compares the format itself with the DPM tool; other ODCS tools have checks of their own.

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
