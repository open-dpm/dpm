# Runbook: {namespace}/{entity}

## Product and ownership

| Item | Value |
| --- | --- |
| Product | `{namespace}/{entity}` |
| Owner | {team, email} |
| On-call | {contact or escalation link} |
| Current contract | {manifest path and exact version} |
| Producer | {system and operational runbook link} |
| Consumers | {registered consumers and contacts} |
| SLA | {path to sla.yml} |

## Infrastructure

Record the actual producer, storage location, access mechanism and monitoring links.
Link the operating team's procedures for these systems. Contract validation does not
operate the producer, transport, storage or consumer processes.

## Contract checks

Run from the repository root, replacing paths with this product's paths:

```bash
dpm validate {namespace}/{entity}/manifest.yaml
dpm governance {namespace}/{entity}/manifest.yaml
```

If the product declares `metadata.conforms_to`, also check its canonical registry:

```bash
dpm validate-conformance {namespace}/{entity}/manifest.yaml --registry-path {registry_path}
```

Read the finding, correct the referenced file or manifest, rerun the check and request
review from the product's `CODEOWNERS`. Record the source commit and CI result in the MR.

## Common incidents

| Symptom | Investigation | Responsible team |
| --- | --- | --- |
| Missing or malformed contract file | Check the path, YAML/JSON and manifest references | {owner/steward} |
| Schema compatibility failure | Compare the proposed schema and supported consumer versions | {producer + consumers} |
| Canonical conformance failure | Check mandatory attributes, types and rename mappings | {owner + model steward} |
| Stale or unavailable data | Check the producer's own monitoring and operating runbook | {producer operations} |
| Consumer failure | Identify the exact contract version and contact its registered owner | {consumer team} |

Escalation: {first contact} → {on-call} → {owner}. Record the incident, affected
contract versions and known consumers before applying a recovery procedure.

## Schema and contract changes

1. Change the schema, semantics or SLA on a branch; update the manifest changelog.
2. Check the required version and compatibility with the supported consumers.
3. Run contract checks and obtain the required review.
4. Coordinate publication and consumer migration through the team's release process.

For a breaking change, plan a new major version alongside the supported version,
with an agreed migration window and consumer contacts. Record the migration guide
and support deadline; a version number alone does not perform the migration.

## Rollback

Record the last working contract version, source commit and publication identifier.
Agree the impact on producers and consumers, prepare a reviewed corrective change,
and rerun contract checks. Reverting a contract file does not roll back stored data
or deployment state; use the relevant system's own recovery procedure.

## Monitoring and maintenance

- Contract/CI results: {link}.
- Producer and consumer dashboards: {links}.
- SLA monitoring and alerts: {links}.
- Review ownership, contacts, declared consumers and support deadlines regularly.

## Incident history

| Date | Affected version | Impact | Resolution | Follow-up owner |
| --- | --- | --- | --- | --- |
| {date} | {version} | {impact} | {resolution} | {team} |
