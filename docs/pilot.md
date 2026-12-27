# DPM pilot

[Русская версия](ru/pilot.md)

The goal of a pilot is to test on one real change whether DPM finds a problem before the consumer does. One dataset, one producing team and one consuming team are enough to start.

## Choose the data

A suitable dataset:

- is read by at least one team besides the producer;
- has changed in the last six months;
- has an owner who is ready to say what the fields mean.

The worst start is a dataset without an owner, or ten datasets at once.

## Steps

| Step | Who takes part | Result |
| --- | --- | --- |
| 1. Review a past change that broke a report or needed manual reconciliation | Producer, consumer | Description of the case and the time it took |
| 2. [Install DPM](install.md) | Platform team | A trial MR with a breaking change is refused |
| 3. Describe the dataset: schema, units, grain, time, SLA | Producer, consumer, steward | Contract 1.0.0, disputed fields agreed |
| 4. Record critical consumers in `consumers.yml` | Steward | It is visible whom a change affects |
| 5. Repeat the past change as an MR | Producer | DPM's decision and the required version |
| 6. Make one real change | Producer, consumer | A released version, with v2 and a migration if needed |
| 7. Review the results | Data owner | A decision: extend, improve or stop |

`consumers.yml` may stay empty. It lists those whose work must not break. While it is empty, versions are released with a warning.

## What to measure

Record the values before the start and compare them at the end:

- time spent investigating one change of schema or meaning;
- number of incompatible changes found by DPM before the merge, and how many the consumer confirmed;
- number of refusals that turned out to be false;
- time needed to describe one dataset.

Agree on the success criterion in the first step. For example: the past error is caught in an MR, and describing the next dataset takes no more than a day.

## What to say in advance

- DPM checks descriptions, not the data itself. If the producer declares rubles and sends kopecks, DPM will not see it: that needs a data quality check.
- DPM does not convert data or migrate consumers. It shows whom a change affects.
- The list of consumers is incomplete until it is compared with access logs.
- `dpm context` prepares a description for an AI agent without calling a model. Before you pass the file to an external model, check that it contains nothing it should not.

## After the pilot

Add datasets one at a time, starting with those that have critical consumers. When two datasets describe the same entity, for example an order, define a [shared model](canonical-model.md). The [guide to roles](roles.md) explains who does what.
