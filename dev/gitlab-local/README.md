# GitLab reference integration

DPM checks the proposed merge on a self-managed GitLab server. A separate protected job publishes the accepted Git commit and updates the publication journal. The [platform setup guide](../../docs/ci-gitlab.md) describes the trusted CI configuration, permissions, runners and Git refs.

## Build the offline kit

From the repository root, use a Python environment with the build tools from `ci/build-constraints.txt`. Choose a new output directory.

```sh
python3 -m venv /tmp/dpm-kit-build
/tmp/dpm-kit-build/bin/python -m pip install -r ci/build-constraints.txt
python3 dev/gitlab-local/prepare.py --build-python /tmp/dpm-kit-build/bin/python --output /tmp/dpm-kit-v0.3.1
```

The builder packages the current DPM wheel and pinned CPython 3.12 Linux ARM64 dependencies. It writes the archive, file inventory and hashes to the selected directory. `runtime/` contains the gate and installer. `ci-agent.py` handles preview and protected publication. `runner_guards.py` generates the shell guards for the two runners and the server hook. The platform team supplies its own trusted project, refs, runners and credentials.

## What was exercised

The reference installation used GitLab and GitLab Runner 18.2.2 on ARM64, with Git over HTTP and merges through the web interface. The local acceptance runs covered protected merges, separate major versions, publication retries and atomic failure recovery. SSH and production rollout require separate validation. The controller of that stand was removed in 0.4; it is available in the Git history of v0.3.1.

To reproduce the four order-contract scenarios on a fresh checkout, run the [standalone demo](../../demo/README.md). The [presenter guide](../../docs/demo/orders.md) links to two recordings of the reference GitLab installation.
