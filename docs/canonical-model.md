# Canonical model conformance (Enterprise Data Model)

[Русская версия](ru/canonical-model.md)

DPM lets a data product declare that it represents a shared business entity —
`Customer`, `Account`, `AircraftObservation` — and checks, in CI, that it
actually carries that entity's mandatory attributes. In DMBOK terms this is
conformance to the **Enterprise Data Model**: *"any project-level data model
must be based on the EDM."* It is **not** referential integrity (foreign keys
between rows); it is a design-time standard about an entity's structure and
meaning.

## The two artifacts

1. **Canonical entity** — the enterprise-level definition of a business
   concept. A definition *without rows*: not a dataset. It is itself a DPM
   contract (`manifest.yaml` + `schema.avsc`) marked `kind: canonical_entity`.
2. **Data product** — a normal product (one that *publishes rows of* the
   entity) that opts in with `metadata.conforms_to`.

A product that merely *references* an entity by id (e.g. an `orders` table with
a `customer_id` column) does **not** conform to `Customer` — its rows are
orders, not customers. Only products whose rows *are* the entity declare it.

## Defining a canonical entity

Entities live in a registry — typically a dedicated repository owned by the
data-architecture team. Keep each major version in its own directory so live
majors coexist during migration:

```
canonical/
  customer/
    CODEOWNERS              # entity owner; nearest-CODEOWNERS-wins (see codeowners.py)
    v1/  manifest.yaml schema.avsc   # status: deprecated, with a sunset_date
    v2/  manifest.yaml schema.avsc   # status: active
```

The entity's **mandatory attributes are the non-nullable fields** of its
`schema.avsc`. A field is optional only when its Avro type includes `null`;
a default or `required: false` alone does not make it optional.
Create one with `dpm init --model NAME`.

## Declaring conformance

In the product manifest:

```yaml
metadata:
  conforms_to:
    - entity: "order@1"                  # pin the MAJOR version only
      rename:
        created_at: "placed_at"          # canonical attribute -> physical field
```

- Attributes match **by name** by default; use `rename` only where the physical
  field name differs from the canonical attribute name.
- Pin the **major** (`name@1`). Minor additions to an entity are optional by
  construction, so they never break a conformer — no need to bump the pin.

Check it:

```bash
dpm check --models path/to/canonical
```

A missing mandatory attribute, an incompatible type, or a nullable field used
for a mandatory attribute fails the build (`conformance_missing_attribute`,
`conformance_type_mismatch`, `conformance_nullable_attribute`). A product with
no `conforms_to` is outside the EDM and is ignored.

## Evolving an entity

A compatible optional attribute must have a supported default and remain readable in both directions. Confirm its MINOR version in the working major. An editorial description change can use PATCH.

For a breaking change, create a separate `vN/` directory with the new major version. Add a top-level `predecessor` referencing the exact published lower version of the same entity, for example `predecessor: {product: canonical/order, version: 1.0.0}` when that is the published identity. Keep the old directory available while conformers migrate. The owner coordinates retirement outside the automated release workflow, which rejects branch removal and retirement.

### Who still needs to migrate?

Before a major bump or a sunset, list the conformers so you can notify them:

```bash
dpm graph --format json
```

In `edges`, find the products whose `entity` is `customer@1`; `products` lists the
owner of each. When a change touches the model itself, `dpm release-check` reports its
conformers and their registered consumers in `affected_conformers`.

> **Limitation.** The list is only as complete as the manifests visible under
> the contracts directory. In a multi-repo setup, products live in many domain repos, so
> run this against an aggregated checkout or a central catalog to be
> exhaustive. With a single repo it covers exactly that repo.

## CI wiring (GitLab)

The protected release check validates declared canonical requirements against the registry selected by the platform configuration. Configure the registry root and the trusted CI project as described in the [GitLab integration guide](ci-gitlab.md).
