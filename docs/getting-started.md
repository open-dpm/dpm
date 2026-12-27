# Getting Started

[Русская версия](ru/getting-started.md)

## Install

You need Git and Python 3.11 or newer. From a terminal, download the release and install it in a virtual environment. Keep the repository open for the examples below.

```bash
git clone --branch v0.4.0 https://github.com/open-dpm/dpm.git
cd dpm
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

## Check the examples

```bash
dpm check --contracts examples --models examples/canonical
```

One pass covers structure, governance, SLA and conformance to the canonical models. To check one contract, name its directory: `dpm check examples/orders/orders --models examples/canonical`.

## Create your own repository

Run these commands in a clone of your own contracts repository with an `origin` remote and a `main` branch.

```bash
dpm init
git add . && git commit -m "Add DPM layout" && git push origin main
dpm publish --init --push
```

`dpm init` creates three files:

| File | Purpose |
| --- | --- |
| `dpm.yaml` | Where contracts, models and consumer registrations live |
| `dpm-policy.yaml` | Company requirements; empty at first |
| `consumers.yml` | Critical consumers and the exact version each one reads; may stay empty |

`dpm publish --init --push` starts the publication history: it creates the `dpm-published` branch on the remote. Do this before adding contracts. A contract that is already on `main` at this moment is released only with its next version change.

## Create a contract

```bash
git switch -c stock
dpm init warehouse/stock --team warehouse --email stock@example.com
dpm check
```

The files appear in `contracts/warehouse/stock/v1/`:

| File | Contents |
| --- | --- |
| `manifest.yaml` | Version, owner, links to the other files |
| `schema.avsc` | Fields in the [supported Avro profile](avro.md) |
| `semantics.yml` | Units, time basis and grain |
| `sla.yml` | Freshness, availability, retention |
| `physical_layout.yml` | Topics and tables; optional |
| `runbook.md` | What to do when the data is late or wrong; required for products tagged `critical` or `tier-1`, with no `TODO` left |

Replace the example fields and descriptions with your own. When leaving out an optional file, remove its reference from the manifest. If a field contains personal data, mark it `"pii": true` in the schema and set `metadata.pii: true`.

If an AI agent helps to edit contracts, run `dpm init --agent-skill`. To give agents instructions for using the data, see [Skills and context for AI agents](skills.md).

## Release it

```bash
git add . && git commit -m "Add stock contract"
dpm release-check           # compares HEAD with origin/main
```

Open a merge request. After the merge, on an up-to-date `main`:

```bash
dpm publish                 # shows what would be released
dpm publish --push          # records stock 1.0.0 as a release tag
```

Critical consumers can now register the exact version in `consumers.yml`. Registration is optional: without it, versions are released with a warning. From here on, `release-check` names the consumers a change affects and the version it needs. An incompatible change goes into a separate `v2/` directory while `v1/` stays available. See the [release rules](release-policy.md).

Let CI run `release-check` on merge requests and `publish --push` on `main`, and allow only that job to push `dpm-published` and `dpm/releases/*` tags. A ready [GitLab configuration](ci-gitlab.md#docker-jobs) does this.

## Conform to a canonical model (EDM)

When several products publish the same business entity, describe it once:

```bash
dpm init --model order --team architecture --email edm@example.com
```

Declare `metadata.conforms_to` in each product; `dpm check` then compares them with the model. See [canonical-model.md](canonical-model.md).
