# Data steward guide

Set up a GitLab repository for a business domain such as `warehouse`. The domain team maintains the contract files. The platform team connects the repository to the protected merge gate and publisher described in [Step 3](#step-3-connect-our-checks-cicd).

Replace `gitlab.example.com` with your GitLab host and the `data` group with your own.

Work with the domain developers to agree on the schema, semantics and SLA before opening the first merge request.

---

## Step 1. Create the domain repository

1. **New project → Create blank project**.
2. **Project name:** the domain, e.g. `warehouse`.
3. **Namespace:** the **`data`** group.
4. Untick "Initialize repository with a README".
5. **Create project**.

You now have an empty `data/warehouse`.

---

## Step 2. Add a directory for the first manifest

Manifests live as `manifests/<entity>/` — one entity per directory. For warehouse stock, that's
`manifests/inventory/`.

Copy the template files from `data/dpm` (the `templates/` folder). For each file: open the
template in `data/dpm`, click **Open raw**, copy the text; then in your repo click **New file**,
paste it, and save under the right name (drop the `-template` suffix):

| From `data/dpm/templates/` | To your repo |
|---|---|
| `manifest-template.yaml` | `manifests/inventory/manifest.yaml` |
| `schema-template.avsc` | `manifests/inventory/schema.avsc` |
| `sla-template.yml` | `manifests/inventory/sla.yml` |
| `semantics-template.yml` | `manifests/inventory/semantics.yml` |
| `physical_layout-template.yml` | `manifests/inventory/physical_layout.yml` |
| `runbook-template.md` | `manifests/inventory/runbook.md` |

These six templates give you a complete example for a domain team. A physical layout is optional. Governance requires a runbook for products tagged `critical` or `tier-1`. Every file referenced by your manifest must exist. Fill the placeholders and owner/contact details in the files you use. Name a reviewer with the domain team. For DPM’s per-directory ownership convention, add a `CODEOWNERS` file beside the manifest containing `* @your-team` with the actual reviewer handle. The platform team configures required approvals in GitLab. For semantics
time references, use a declared Avro `timestamp-millis` field such as `created_at`, or the explicit string `"none"`. If keeping the
example `customer_email` field, set `metadata.pii: true`; otherwise remove the
example and set PII according to the actual fields. The schema template uses the
[supported Avro profile](avro.md); enums and UUID validation are outside it.
Run `dpm validate manifests/inventory/manifest.yaml` and
`dpm governance manifests/inventory/manifest.yaml` on the filled bundle.

For more entities, just create more folders next to it: `manifests/shipments/`,
`manifests/suppliers/`, and so on.

---

## Step 3. Connect our checks (CI/CD)

Ask the platform team to configure the domain repository with its catalogue and registry roots, a protected CI configuration, separate preview and publisher runners, and the server-side merge gate. See the [GitLab integration guide](ci-gitlab.md).

## Step 4. Verify the project configuration

The platform team verifies protection for the target branch, publication checkpoint and release tags. The MR preview reports the decision for the proposed commit. The gate checks the merge candidate against the current target before accepting it.

## Step 5. Propose a contract change

1. Edit the working major on a separate Git branch and open a merge request.
2. Open the DPM preview job and inspect its report. When a compatible change requires a version bump, confirm the suggested version in the manifest and let CI run again.
3. For an incompatible change, propose a separate major that still satisfies the applicable canonical model. Keep the previous major available. After an accepted merge the protected publisher records the accepted version in Git.

## Step 6. "Why is the check red" cheat sheet

| Message in the log | What it means | What to do |
|---|---|---|
| `Missing required metadata field: …` | a required field is empty | fill in `name` / `namespace` / `description` / `owner` |
| `owner_required` | no owner team or email | add `owner.team` and `owner.email` |
| `pii_flag` | no `pii` field, or it is not true/false | set `pii: true` or `pii: false` |
| `pii_conflict` | `pii: false`, but a schema field is marked `"pii": true` | make them agree: either `pii: true`, or remove the field flag |
| `Schema file not found` | the path to `schema.avsc` is wrong | check the file name/location |
| `version … does not match SemVer` | version is not like `1.0.0` | fix `manifest_version` |
| `Breaking changes require MAJOR version bump` | a breaking change (field removed/renamed/retyped) | create a separate supported major and follow the migration process in Step 8 |
| `changelog …` | no changelog entry | add an entry to the manifest's `changelog` |
| `conformance_missing_attribute` | a canonical entity you declared requires an attribute your schema lacks | add the field, or map it with `rename` (see Step 9) |
| `conformance_type_mismatch` / `conformance_nullable_attribute` | the field exists but its type is incompatible or nullable for a mandatory attribute | fix the field type / make it non-nullable |
| `conforms_to_unresolved_version` | the selected registry cannot resolve this entity major | verify the registry, entity name and major, then agree on a migration if needed |
| `no manifests found under selected catalogue roots` | the selected directory contains no discoverable manifests | point `--base-path` at your catalogue root and check where the manifest was saved |

---

## Step 7. Manifest versions (in brief)

`manifest_version` is `MAJOR.MINOR.PATCH`:
- removed/renamed a field, changed a type → bump **MAJOR** (`2.1.0` → `3.0.0`);
- added a nullable field with a supported default, compatible in both Avro directions → bump **MINOR** (`2.1.0` → `2.2.0`);
- clarified descriptions, SLA comments or explicitly allowed descriptive strings → **PATCH** (`2.1.0` → `2.1.1`);
- strengthened a supported SLA promise → **MINOR**;
- weakened or removed a supported SLA promise → a separate **MAJOR**, preserving the old branch.
And add a short entry to the manifest's `changelog`.

Automatic SLA comparison currently covers maximum data age, availability target
and production-data retention duration. Changes to other conditions, or ambiguous
calendar durations, are refused for automatic validation. See the exact
[SLA profile and limits](release-policy.md#declared-sla-changes).

**A MAJOR change is special — it is not just a bigger number.** A breaking change must not
break live consumers without warning. You publish the new version **side by side** with the
old one and run a managed migration before the old one is retired. The **data owner** sets the migration deadline (`sunset_date`). See Step 8 for how to run it.

---

## Step 8. Running a major-version migration

The data owner sets `sunset_date` as the planned end of support for the old version. The steward records that date in the `deprecation` section and coordinates the migration.

1. **Publish the new version side by side** with the old one. Create a new working major, set its `manifest_version`, and add a top-level `predecessor` with the same product and its exact previously published version. Keep the old directory supported. To announce deprecation, set
   `status: deprecated`, `deprecation.successor` → the new version, and a `migration_guide`.
2. **Find the affected consumers.** Start with the consumer registry to see each registered ID, its criticality and its exact published version. Compare it with the declared downstream dependencies in `lineage.downstream`. Check access records and usage metrics with the teams to identify live consumers missing from either list.
3. **Work consumers in priority order:** **critical first** (reach out personally, agree a plan
   and a date), then high/medium, then the non-critical tail (bulk notice + the deadline).
4. **Coordinate the switch.** Share the change, migration guide and planned end of support with each consumer. Once the new major is published, each consumer tests its workload and proposes a separate registry change to its exact published version.
5. **Track** progress in `deprecation.remaining_consumers` (status + target date), at least for
   the critical/known consumers.
6. **If a critical consumer cannot migrate by `sunset_date`** — this is the conflict you
   resolve: ask the data owner to **extend** the support window. Do not cut off a
   critical consumer just to hit a date.
7. At the agreed review date, record the remaining consumers and the owner's decision to extend support or retire the service. DPM does not discover live connections or automatically retire a major.

## Step 9. (Optional) Declare conformance to a canonical model

If your product **publishes a shared business entity** (its rows *are* customers, accounts,
aircraft observations, …), the data-architecture team may define that entity in a central
**canonical registry**, and your product should conform to it. Declare it in the manifest:

```yaml
metadata:
  conforms_to:
    - entity: "order@1"                  # pin the MAJOR version only
      rename:
        created_at: "placed_at"           # only where your field name differs
```

The check then requires your schema to carry every **mandatory** attribute of that entity,
with a compatible, non-nullable type. A product that only *references* an entity by id (e.g.
an `orders` table with a `customer_id`) does **not** conform — its rows are orders, not
customers, so leave `conforms_to` out. Full workflow (defining entities, evolving them,
sunset): `data/dpm` → `docs/canonical-model.md`.

## If you get stuck

- A reference to copy from: `data/dpm` → `examples/orders/orders/`.
- What is checked and why: `data/dpm` → `docs/DATA_GOVERNANCE_SPEC.md`.
- Connecting to a canonical model: `data/dpm` → `docs/canonical-model.md`.
- Seeing the conformance graph (`dpm graph`): `data/dpm` → `docs/visualization.md`.

## One-line summary

Create `data/<domain>` → fill the `manifests/<entity>/` bundle and name its reviewers → run local
checks → review through MRs under the project's protected release process. The protected publisher records accepted versions after merge.
