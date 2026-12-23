---
name: dpm-contracts
description: Create and change data contracts in a DPM repository. Use when adding a contract, editing files next to manifest.yaml, fixing a failed dpm check or dpm release-check, or planning a move to a new major version.
compatibility: Requires git and the dpm command
---

# Data contracts with DPM

`dpm.yaml` in the repository root says where contracts, models and consumer registrations live. One contract is one directory with `manifest.yaml` and the files it names.

## Rules

- Do not guess business meaning: units, scale, time basis, personal data, SLA. Ask the owner named in `manifest.yaml`.
- Never make a check pass by weakening `dpm-policy.yaml`, removing a consumer, or changing `pii`, units or an SLA promise. Report the conflict instead.
- Do not run `dpm publish --push`. The publication job does it after the merge.
- `cannot_validate` and `unsupported` are not success. Fix the input or say what is missing.

## Create a contract

1. Run `dpm init NAMESPACE/NAME --team TEAM --email EMAIL`.
2. Fill in the schema. Use `decimal` for money and `"pii": true` for personal data. Allow null only when a value can really be missing.
3. Fill in units, grain and time basis in `semantics.yml`, then `sla.yml` and `runbook.md`. Replace every TODO or list it for the owner.
4. Run `dpm check` and correct the named files until it passes. Read the warnings too.

## Change a contract

1. Edit the files on a branch.
2. Set `manifest_version`, `metadata.updated_at` and a new `changelog` entry.
3. Run `dpm check`, commit, then run `dpm release-check`. It compares commits, so uncommitted edits are ignored.
4. Tell the user the decision, the required version and the affected consumers.

## Fix a failed check

Run the failed command again with `--output report.json` and read `findings`.

| Finding | What to do |
| --- | --- |
| `insufficient_bump` | Use `suggested_version`. If the required change is major, follow the next section |
| `table_cannot_follow` | Make the new column optional with a null default. For a new major, name a new table |
| `conformance_*` | Add the attribute or map it with `rename` in `conforms_to` |
| `invalid_skill` | The skill mentions a field or file that no longer exists. Update its instructions |
| `runbook_section`, `runbook_unfinished` | Ask the operating team for the missing facts |
| `consumers_unknown` | Restore the registry file named in `dpm.yaml`. It may be empty. Do not invent a consumer |

## Move to a new major version

1. Keep `v1/` unchanged. Copy it to `v2/` and make the incompatible change there.
2. In `v2/manifest.yaml` set `manifest_version: 2.0.0` and `predecessor` with the product and its last published version. Start a new `changelog`.
3. In `v2/physical_layout.yml` name a separate table.
4. Update the skills and the runbook in `v2/`.
5. After publication, each consumer changes its own version in `consumers.yml` in a separate merge request.
6. Keep `v1/` until its owner decides to end support.
