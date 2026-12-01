# Who does what when a data contract changes?

[Read this guide in Russian](ru/roles.md)

The orders team wants to send amounts in kopecks. Finance still reads each number as rubles. The reporting program can still read the file. Two orders worth 200 rubles would show up as 20,000 rubles in the report. A data contract gives the teams a place to agree on the unit. DPM can check the declared change before it reaches the shared branch. [See the orders demo](demo/orders.md).

## Who to bring to a pilot

Start with one data product and one team that uses it. The same person can cover several roles.

| Responsibility | Who usually takes it | What they do |
| --- | --- | --- |
| Own the product | Domain data owner | Agrees on what the product promises, names a contact in the manifest and decides how long to support each version. |
| Describe the data | Domain developer and data steward | The developer describes the events their system produces. The steward checks field meanings, units and known consumers with the people who use the data. |
| Operate the data feed | Custodian, often the domain engineering team | Runs the pipeline, maintains the runbook and delivers the data in each supported format. |
| Maintain shared definitions | Data office or data architect | Owns the canonical model when domains share a definition such as an order. Agrees with the domain on how local fields map to it. |
| Use the data | Analyst, reporting team or downstream service owner | Finds the product and its owner in the catalogue, checks the contract against a real use case and coordinates a change to its registered version. |
| Review and publish changes | Designated reviewer and platform team | The reviewer assesses the proposed change. The platform team configures approval rules, DPM checks and the protected job that publishes an accepted version. |

## Walk one change through review

1. **Propose.** The orders developer opens a GitLab merge request. The steward checks the proposed unit against the shared order definition. The finance analyst explains how the revenue report interprets the amount.
2. **Read the decision.** In the demo, DPM blocks the change because the declared scale conflicts with the canonical model. A new version number alone cannot resolve a unit conflict. For a compatible addition, such as an optional delivery note, DPM suggests a version and the author confirms it in the manifest.
3. **Publish.** The reviewer follows the team's approval rules. At merge, the configured GitLab gate checks the candidate against the current history. After an accepted merge, a protected job records the exact contract version in Git.
4. **Migrate when needed.** For a breaking change that meets the shared model, the producer can publish a separate major and keep the old one available. Each consumer tests its own workload and updates its registration to the chosen published version. The steward follows up with critical consumers first. The owner reviews remaining users and actual usage before deciding when support can end. DPM knows the registered versions. The teams verify live connections and carry out the migration.

**First meeting.** Bring one recent change, the producer who proposed it and someone who uses the field. Agree on the result both teams expect. Then [try a contract](getting-started.md) or [walk through the GitLab demo](demo/orders.md). For the migration procedure, see the [steward guide](steward-guide.md#step-8-running-a-major-version-migration).
