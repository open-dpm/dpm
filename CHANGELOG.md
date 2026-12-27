# Changelog

All notable changes to this project are documented in this file.

## [0.4.0] - Unreleased

### Added

- Declared measurements support count, mass, ratio and duration in addition to currency.
- `dpm export odcs` writes a contract as ODCS 3.2.0. A contract can also use an ODCS file as its schema with `schema.format: odcs`. See [Working with ODCS](docs/odcs.md).
- `dpm release-check` refuses a schema change that the Iceberg table named in `physical_layout.yml` cannot follow, such as a non-null default in format version 2. See [Iceberg tables](docs/release-policy.md#iceberg-tables).
- `ci/gitlab/docker.yml` runs the checks and publication on ordinary GitLab runners, without changes on the GitLab server. See [the guide](docs/ci-gitlab.md#docker-jobs).
- `scripts/build_offline_kit.sh` builds images for `amd64` and `arm64`, the source archive and checksums for networks without internet access. Guides to [installation](docs/install.md) and a [pilot](docs/pilot.md).
- All guides are available in English and [Russian](docs/ru/README.md).
- A contract can include [Agent Skills](docs/skills.md) in the `skills` list. Their files belong to the release, and `dpm check` refuses a skill that names a missing field or file.
- `dpm context` writes one contract as a single Markdown or JSON file for an AI agent or a new reader.
- `dpm check` compares the columns in `physical_layout.yml` with the schema and checks that a runbook covers where the data runs, incidents and recovery.
- `dpm init --agent-skill` adds instructions for AI agents that edit contracts.
- `dpm init` creates the repository layout, a contract or a canonical model without overwriting files.
- `dpm publish` records accepted versions as release tags from any CI job, without the server-side GitLab gate. Dry run by default. `dpm.yaml` declares the repository layout.
- Avro checks support `boolean`, `float`, `bytes`, `decimal`, dates and times, `timestamp-micros`, `uuid`, enums, arrays, maps, `fixed` and nested records. DPM refuses pairs that the native Avro checker accepts but readers cannot decode safely, such as a changed decimal scale. See [the profile](docs/avro.md).

### Changed

- **Breaking:** the CLI is now `init`, `check`, `release-check`, `publish` and `graph`. `check` replaces `validate`, `governance` and `validate-conformance`; `release-check` replaces `check-release`, `check-version`, `breaking-changes`, `suggest-version` and `analyze-impact`; `graph --format json` replaces `conformance-impact`. See [the migration table](README.md#migrating-from-03).
- **Breaking:** `release-check` reads published versions from the remote. It refuses to decide without a started history or when a change moves the checked directories.
- **Breaking:** for products tagged `critical` or `tier-1`, an empty or missing runbook section and a remaining `TODO` are now errors. For other products they are warnings. A physical layout that names an unknown column or an invalid partition transform is refused.
- A product without registered consumers can be released: `release-check` warns with `no_registered_consumers` instead of refusing every version after the first. The registry file itself is still required.
- The Docker image is based on `python:3.12-slim-bookworm`, runs without root and is published for `amd64` and `arm64`.
- An empty owner team, owner email or required metadata field is refused like a missing one.
- Templates ship inside the package and are used by `dpm init`.
- Examples, templates and the demo use `decimal(18,2)` for money instead of `double`.
- Company release requirements are read from `dpm-policy.yaml` in the contracts repository. The rule for `orders/orders` that was built into DPM is now only part of the demo. A change must satisfy the policy of both compared commits, so a merge request cannot relax its own check.

### Removed

- The unused format-neutral schema prototype in `dpm.schema`.
- The controller of the original GitLab stand (`dev/gitlab-local/integration.py`), the obsolete `ci-check.py` and the `pydantic` dependency. The gate, the CI agent and the kit remain.

## [0.3.1] - 2026-12-02

### Changed

- The GitLab integration guide, orders presenter guide, generated demo report and slides are now available in English.
- Both GitLab demos have new English and Russian narration. The [presenter guide](docs/demo/orders.md) links to each recording with on-screen explanations in the same language.
- A [guide to roles](docs/roles.md) follows one contract change from proposal to publication and consumer migration. The [roles](docs/ru/roles.md) and [demo](docs/ru/demo/orders.md) guides also have Russian editions.

### Fixed

- The optional CODEOWNERS job in the DPM developer pipeline checks changed files and their assigned reviewers in the same Git checkout, including when the command runs from a subdirectory or selects an explicit repository.

## [0.3.0] - 2026-12-01

### Added

- `dpm check-release` checks a proposed change against the last published contract in its major version. It evaluates Avro compatibility, declared measurement semantics, SLA changes, canonical requirements and registered consumer versions.
- Providers can publish a separate major alongside its supported predecessor. Consumers can migrate individually to an exact published version. A trusted publisher in the local GitLab integration records the accepted contract in Git after merge.
- The orders demo runs two Avro consumers against four independent change scenarios. Two narrated GitLab recordings show a compatible field addition and a proposed change from rubles to kopecks. [Adding a delivery note (MP4, 2:42)](https://github.com/open-dpm/dpm/releases/download/v0.3.0/orders-mr-desktop.mp4) · [Rubles and kopecks (MP4, 2:01)](https://github.com/open-dpm/dpm/releases/download/v0.3.0/orders-rubles-kopecks.mp4).

### Fixed

- Avro checks use the pinned runtime engine `avro==1.12.2`, preserve native full
  names/defaults and report both reader/writer directions. Either incompatibility
  fails the check. Valid constructs outside the verified profile are explicitly
  `unsupported`; invalid defaults/types are refused. See [the profile](docs/avro.md).
- Conformance and graph use native Avro nullability and logical annotations:
  `required: false` is not an Avro nullable type, and plain `long` does not satisfy
  canonical `timestamp-millis`. Defaults are reported separately from compatibility.
- Git comparisons now pin both commits and share catalogue discovery, declared
  resources and qualified branch identities across change, version, impact and
  conformance checks. Directory moves, resource-only edits and removals are visible;
  dirty or deleted working files do not affect the selected snapshots.
- Catalogue roots are explicit (default `.`), without an `examples/` fallback or
  fixed schema filename. Flat and `vN/` layouts are supported; duplicate branches,
  invalid versions, escaping resource paths, symlinks and submodules are refused.
- Git reports bind commits and roots; consumers reject a different selection.
  Unbound reports require explicit local mode. Add/remove version checks refuse
  an unavailable predecessor instead of guessing lifecycle policy.
- Git and input read/parse failures now refuse checks with `cannot_validate` and a
  nonzero exit instead of silently becoming empty changes or schema fields.
  JSON reports distinguish completed validation failures from unavailable checks;
  version/impact consumers reject missing, malformed or uncompleted change reports.
- A missing file in a valid Git commit remains distinct from an invalid ref or
  unavailable object. Valid new files and unchanged comparisons retain their behavior.

### Removed

- Removed quality-rules completely: the manifest section, rules format, validator,
  CLI command, examples, template and CI job. No external declaration or adapter remains.
- Existing manifests containing `quality_rules` now fail structure/governance validation,
  including null or empty values and canonical entities. Migration: remove the section
  and delete its rules file. Other contract checks remain available.

## [0.2.0] - 2026-07-08

### Added

- `dpm graph` command — renders the conformance graph (data products ↔ canonical entities) as
  Mermaid or JSON: entity nodes carry status and mandatory-attribute counts, edges show
  attribute renames, and entities with no conformer or products outside the EDM are visible.
  See [docs/visualization.md](docs/visualization.md).
- Example catalog modelling a small online store: canonical entities `customer` (v1 deprecated
  / v2 active), `order`, `product`, `payment` and `address`, with data products across the
  `customers`, `loyalty`, `orders`, `catalog`, `payments`, `partners` and `marketing` domains —
  several publishing the *same* canonical entity (e.g. three order channels conform to `order@1`).

### Removed

- The aviation `flights` example and its `aircraft_observation` canonical entity, replaced by the
  online-store catalog above.

## [0.1.0] - 2026-06-29

Initial public release.

### Added

- Data Product Manifest format — a multi-file definition of a data product: schema (Avro),
  semantics, quality rules, SLA, physical layout, runbook and ownership
- CLI: `validate`, `validate-rules`, `governance`, `breaking-changes`, `suggest-version`,
  `validate-conformance`, `conformance-impact`
- Validators for manifest structure, quality rules, governance requirements, SemVer bumps
  and Avro breaking-change detection
- Enterprise Data Model (EDM) conformance: canonical entities as versioned contracts
  (`kind: canonical_entity`), opt-in `metadata.conforms_to` with rename mapping, and a
  conformance check that a product carries every mandatory canonical attribute with a
  compatible, non-nullable type; `conformance-impact` lists the products conforming to an
  `entity@major`
- `kind`-aware validation: canonical entities skip the SLA / quality-rules / lineage / PII
  requirements that only apply to row-bearing data products
- Example data product (`examples/aviation/flights`) conforming to a canonical entity
  (`examples/canonical/aircraft_observation`), plus templates for new manifests and entities
- Docker image published to GHCR; reusable GitLab CI template and GitHub Actions workflow;
  ruff and mypy configuration
