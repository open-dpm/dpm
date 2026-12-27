# Runbook: {namespace}/{entity}

Owner: {team}, {email}. The current version and SLA are in `manifest.yaml` and `sla.yml`.

## Where it runs

TODO: producer, topic or table, access and monitoring links.

## Incidents

| Symptom | First check | Who |
| --- | --- | --- |
| Data is late | Producer's monitoring, then freshness in `sla.yml` | {team} |
| A consumer cannot read the data | The exact version pinned in the consumer registry | {team} and the consumer |
| `dpm check` fails | The file and field named in the finding | contract author |

## Changing the contract

1. Edit the files on a branch and run `dpm check`.
2. The merge request runs `dpm release-check`. Set the version it requires.
3. For an incompatible change, add a separate major version and agree the migration date with every registered consumer.

## Recovery

TODO: how to replay or restore the data. Reverting a contract file does not roll back stored data.
