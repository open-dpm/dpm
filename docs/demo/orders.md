# What happens to an order when its contract changes?

[Read this guide in Russian](../ru/demo/orders.md)

Customer service reads the amount on each order. Reporting reads the same orders and adds up revenue. The order team wants to change the data it sends. These two GitLab recordings show what the team learns before merging a change. You can watch both without a GitLab account.

| Demo | What to look for | English video | Russian video |
| --- | --- | --- | --- |
| Add a delivery note | A compatible field still needs a new version. The author sees which one to use. | [Watch in English][delivery-en] | [Watch in Russian][delivery-ru] |
| Send kopecks instead of rubles | Both files can be read, yet a report would turn 200 rubles into 20,000. | [Watch in English][units-en] | [Watch in Russian][units-ru] |

The GitLab merge requests (MRs) and job links below open **only on the original demo machine**. You can reproduce the four consumer scenarios on your own computer using the [demo instructions](../../demo/README.md). See also the [slides](../../sales-presentation/orders-demo/orders.pptx), [PDF](../../sales-presentation/orders-demo/orders.pdf) and [guide to roles](../roles.md).

## Demo 1. A customer leaves a delivery note

“Please call when you reach the building entrance.” To pass that request to the courier, a developer adds an optional field to the order. Customers who leave it blank can still place orders.

| Step | What to show in GitLab |
| --- | --- |
| 1. Add the field | The [first commit][delivery-first] adds `delivery_note` to `contracts/orders/v1/schema.avsc` with type `["null","string"]` and `default: null`. The manifest still says 1.1.0. |
| 2. Read the refusal | Open [failed job #37][job37] and its artifact `dpm-report.json`. The codes `immutable_release` and `insufficient_bump` explain why the change needs its own version. Version 1.1.0 already identifies the published schema. Adding this optional field calls for a MINOR release, 1.2.0. |
| 3. Correct the version | The [next commit][delivery-next] changes just `manifest_version` in `contracts/orders/v1/manifest.yaml` from 1.1.0 to 1.2.0. |
| 4. Check again | Compare the [two pipelines][delivery-pipelines]. [Job #38][job38] passes with `release_allowed: true` for that commit. The recording ends with [MR !13][mr13] open. |

The author now has a checked proposal for 1.2.0 with a place for the customer's note. Teams using the published 1.1.0 still get the schema they expect. Publication follows an accepted merge. For an example that reached merge, open the [earlier PATCH][mr3].

## Demo 2. Two orders total 200 rubles

The orders are worth 125.50 and 74.50 rubles. The developer proposes sending their amounts as kopecks, with 100 kopecks to the ruble. The Avro type of `total_amount` stays the same. The declared scale in `semantics.yml` changes from 1 to 0.01 within v1. DPM refuses the proposed 1.1.1. The report gives `canonical_unit_mismatch` because the company's order model requires scale 1. [MR !14][mr14] · [Job #39][job39]

What would the report have shown? A separate demo job starts at 1.0.0 and proposes the same unit change as 1.0.1. Its reporting program successfully reads both synthetic files. It treats the numbers in each file as rubles and totals them. The original file gives **200 rubles**, the proposed file **20,000 rubles**. Reporting computes those numbers. DPM catches the declared unit change before merge. [Consumer results from job #35][job35]

## Ten-minute walkthrough for a business audience

Open the report before the meeting. For an **English** report, run the demo from this release with Git and the DPM dependencies installed. Choose a new output directory and open its `index.html`.

```sh
PYTHONPATH=src python3 demo/run_orders.py /tmp/orders-demo-1
```

On the original demo machine, [job #35][job35] also has a downloadable archive. Its saved `evidence/index.html` is in Russian. The sections on removing and renaming the amount are the first and third sections in both reports. Each of the four scenarios starts from a fresh, independently published 1.0.0.

“Customer service is ready to switch to the new amount field today. Reporting is still reading the old one. How can both teams keep working?”

| Minutes | What to show | What the audience sees |
| --- | --- | --- |
| 0–2 | In **Remove the order amount**, expand **What each consumer read**. Start with **Baseline**. | Customer service sees 125.50 and 74.50 rubles. Reporting sees 200 rubles in total. |
| 2–4 | In the same section, open **DPM decision** and the **Candidate preview** rows. | The order model requires an amount. DPM blocks the release. Both existing readers fail on the file without that field. |
| 4–7 | In **Rename the amount field in v2**, show the release decision and **Published versions**. | The contract maps the new field `amount` to the required order amount. Its meaning stays the same. Both v1 and v2 are published. |
| 7–9 | Open **What each consumer read** in that section. Compare the results after customer service switches. | Reporting stays on 1.0.0 and still gets 200 rubles. Customer service switches to 2.0.0 and sees the same amounts on both orders. |
| 9–10 | Ask which two teams at the customer's organization use the same data but release on different schedules. | Together, pick one change and two consumers for a pilot. |

For a question about freshness, the [merged SLA example][mr10] shows how to change the promise in a separate v2 while keeping v1 available.

## Thirty-minute technical walkthrough

| Minutes | Presenter action |
| --- | --- |
| 0–4 | Check the starting branch, the v1 schema, its semantics and the published version in GitLab. |
| 4–10 | In `kruma/dpm-client-v4`, start as a developer from `main` while 1.1.0 is the published v1. Open the schema in **Edit single file**, add the optional delivery note, save to a new branch and choose **Create a merge request for this change**. Show the diff in **Changes** and the start of the pipeline. |
| 10–15 | Open the failed `dpm:check-release` job. Match its SHA to the commit and find `suggested_version` in `dpm-report.json`. |
| 15–20 | Change only the manifest version on the same branch. Compare both runs in **Pipelines** and show the successful check and open MR. |
| 20–26 | In the separate consumer report, show field removal, an old reader ignoring the added sales channel and a new reader getting null for an old order, customer service switching to v2, and the change of unit. |
| 26–30 | Show the [earlier merged PATCH][mr3] if the audience wants to see publication. Choose a change to try in their pilot. |

To rerun the consumer examples on the demo machine, open **Build → Pipelines → New pipeline** on `main` in `dpm-orders-showcase`. The job creates fresh temporary repositories, publishes the baseline and runs four scenarios. Use `dpm-client-v4` for the developer's merge request.

### Before the meeting

- [ ] On the demo machine, open [MR !13][mr13], jobs #37 and #38 and their artifacts. A viewer needs project access. A presenter recreating the change also needs permission to create a branch and a merge request.
- [ ] Download the videos and play them on the presenter's computer so they are ready offline.
- [ ] Open the consumer report and find the removal and v2 scenarios. Rehearse both the live route and the switch to the recording. Allow 8–12 minutes for the business walkthrough and 25–35 minutes for the technical one. Record the presenter's name, date, actual time and any step that needed a prompt.

## Questions to expect

| Question | Answer |
| --- | --- |
| Do we copy a directory for a wording change? | Edit the current major. DPM recommends a minimum version, the author confirms it and the publisher records it in Git after merge. Create a separate working directory for a new major. |
| Who decides when v1 support can end? | The registry lists declared consumers and their exact versions. The owner checks actual usage, coordinates migrations and decides whether to extend or end support. |
| Who converts kopecks or produces the v2 file? | The producer prepares the data. DPM checks the contract and blocks the incompatible unit change shown here. |
| How can the showcase job pass if a release was blocked? | The job checks expected refusals, approvals and consumer results. A pass means the outcomes matched. The report contains a separate decision for each candidate. |
| What works outside GitLab? | The Avro readers, contract checks and Git operations run locally. The merge gate and automatic publication were tested on the local GitLab installation. GitHub and Bitbucket need their own integration work and verification. |
| How do we measure a pilot? | Pick one data flow and agree with its owner how long a review takes today. During the pilot, track time spent investigating changes, confirmed incompatibilities and false alarms. |

[delivery-en]: https://github.com/open-dpm/dpm/releases/download/v0.3.1/orders-mr-desktop-en.mp4
[delivery-ru]: https://github.com/open-dpm/dpm/releases/download/v0.3.1/orders-mr-desktop-ru.mp4
[units-en]: https://github.com/open-dpm/dpm/releases/download/v0.3.1/orders-rubles-kopecks-en.mp4
[units-ru]: https://github.com/open-dpm/dpm/releases/download/v0.3.1/orders-rubles-kopecks-ru.mp4
[delivery-first]: http://localhost:8929/kruma/dpm-client-v4/-/commit/229b286968bd6459a242e38c0a8b42745c67b08f
[delivery-next]: http://localhost:8929/kruma/dpm-client-v4/-/commit/5a629b3bf6f42d67536ba03720fd862a8686c4c8
[delivery-pipelines]: http://localhost:8929/kruma/dpm-client-v4/-/merge_requests/13/pipelines
[mr13]: http://localhost:8929/kruma/dpm-client-v4/-/merge_requests/13
[mr14]: http://localhost:8929/kruma/dpm-client-v4/-/merge_requests/14
[mr3]: http://localhost:8929/kruma/dpm-client-v4/-/merge_requests/3
[mr10]: http://localhost:8929/kruma/dpm-client-v4/-/merge_requests/10
[job35]: http://localhost:8929/kruma/dpm-orders-showcase/-/jobs/35
[job37]: http://localhost:8929/kruma/dpm-client-v4/-/jobs/37
[job38]: http://localhost:8929/kruma/dpm-client-v4/-/jobs/38
[job39]: http://localhost:8929/kruma/dpm-client-v4/-/jobs/39
