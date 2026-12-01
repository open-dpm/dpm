# Check and publish data contracts in GitLab

A domain team edits the current contract in Git. GitLab shows whether the change can ship and, for supported changes, which version it needs. The platform team sets up the checks once per repository. [Who does what](roles.md)

## Propose a change

1. Edit the contract in its working directory, for example `contracts/orders/v1/`. For a compatible change, confirm the suggested PATCH or MINOR version in the manifest. Past releases are already recorded in Git.
2. Open a merge request (MR). The preview checks the schema, semantics, SLA, declared physical resources, canonical references and registered consumer versions. Editing only a referenced resource also triggers the check, including resources with custom filenames.
3. At merge, the server checks the actual candidate against the current published history. This catches changes made since the preview passed.
4. After an accepted merge, a separate job publishes the exact merge commit. A single `git push --atomic` writes the annotated release tags and the `dpm-published` journal entry together. Consumers can then register the new version.

Until publication finishes, the next merge is blocked. After a transient failure, retry publication of the same commit. If the release inventory is incomplete or corrupt, the job stops and the platform operator investigates. For an incompatible change, keep v1 available and propose a separate v2 that meets the applicable canonical requirements.

## Platform setup for the reference integration

The protected workflow was tested on the reference installation. For a first evaluation, [run the standalone demo](../demo/README.md) on a fresh checkout. For a hosted pilot, the platform team must adapt and test the integration on its own GitLab instance. The [kit guide](../dev/gitlab-local/README.md) covers building the runtime. The settings below describe the reference setup. Site-specific installation, recovery and rollout procedures belong to the platform team.

- Fill in the runtime ID, public configuration SHA-256 and two runner tags in the [CI template](../ci/gitlab/dpm-manifests.yml). Save that configuration in a separate trusted project. Set the domain project's CI configuration path to the full commit SHA of the reviewed configuration, as shown below.
- Install the root-owned offline runtime and the repository's pre-receive hook. Bind the check to the intended project, origin, catalogue and registry roots, bootstrap state and checker. Protect `main`, `dpm-published` and the reserved `dpm/*` tags. An ordinary Developer must be unable to update these refs directly or replace the CI configuration.
- Set the minimum role for pipeline variables to `no_one_allowed`. Skipping the pipeline cannot satisfy the check. A copy of the template in the domain repository can help readers follow the setup. Enforcement depends on the platform-controlled configuration. The job uses the installed checker and ignores author-supplied `DPM_*` overrides.
- Assign separate project-locked runners to preview and publication. Protect the publisher runner and expose its service token only to the protected job on `main`. Both jobs read a fresh, complete bare Git snapshot. They require neither a Docker socket nor a checkout and do not execute author code, hooks, filters or submodules. The publisher recomputes its own plan from the snapshot.
- Bootstrap with an explicit consumer registry (`version: "1.0"`, `consumers: []`), an empty release inventory and a pinned initial journal entry. A missing journal blocks the check. Importing earlier archived releases requires a separate migration.

```text
.gitlab-ci.yml@trusted/dpm-checks:<full-reviewed-commit-sha>
```

## What has been tested

The reference installation used self-managed GitLab CE and Runner 18.2.2 on ARM64, with Git over HTTP and merges through the web interface. The local tests covered permissions, authenticated actor identity, the fresh merge check, atomic rollback, restart and retry. Live SSH, migration of archived releases and production rollout require separate validation. The protected merge and publication integration described here is available for GitLab. GitHub and Bitbucket would each need their own adapter.

The DPM repository's own [developer pipeline](../.gitlab-ci.yml) runs project checks. Its advisory version job has no trusted published history in the default configuration and cannot provide a publication-backed version suggestion. For release decisions, configure the protected gate and trusted history described above.
