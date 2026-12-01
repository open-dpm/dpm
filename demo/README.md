# Two supported order contracts

Run the four independent scenarios from the repository root with Git and the DPM Python dependencies installed:

```sh
PYTHONPATH=src python3 demo/run_orders.py /tmp/orders-demo-1
```

Choose a new output directory for each run. Open `index.html` for the decisions and the actual amounts read by reporting and customer service. Each case starts from the same published `orders/orders@1.0.0` with both consumers pinned to it. Each directory contains the binary Avro fixtures, DPM JSON, consumer observations and a Git bundle with the exact commits and release tags. A failed demonstration assertion makes the process exit unsuccessfully. An expected DPM refusal is a successful demonstration only when its required findings and the consumer results match.

The dedicated [local GitLab project](http://localhost:8929/kruma/dpm-orders-showcase) runs the same program against the installed DPM wheel. Its pipeline checks four disposable Git histories inside one job. The job artifacts include the run commit and pipeline links. The native GitLab gate and automatic publisher were exercised separately in [the integration project](http://localhost:8929/kruma/dpm-client-v4).

These fixtures describe the intended result of a v2 transition:

| Registered demo consumer | Exact contract |
| --- | --- |
| `reporting` | `orders/orders@1.0.0` |
| `customer_service` | `orders/orders@2.0.0` |

`contracts/orders/v1` and `v2` are the working supported branches. PATCH/MINOR edit these directories. Published versions resolve from exact Git commits through annotated release descriptors; they need no copied directories. `consumers.yml` shows manual registrations after both releases are published, not observations of running applications. It cannot be used to pin a first-release candidate before publication.

V2 declares v1 as its predecessor, renames physical `total_amount` to `amount` through `order@1`, and keeps the currency, scale and grain. The producer writes two separate synthetic files. After the pin change, reporting reads the v1 file and customer service reads the v2 file. The demo also exercises field removal, nullable addition with a default, and replacing major currency units with minor units.

The release-policy tests create temporary Git histories with annotated publication tags: publish v1, propose and check v2, publish v2, then change a consumer pin. They also cover accumulated unpublished changes, organizational moves, bare history repositories and decisions after working files are deleted. They never change the project's Git history or run a production publisher.

See [release policy](../docs/release-policy.md) for commands, declarations and limits.
