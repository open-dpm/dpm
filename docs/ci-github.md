# GitHub Actions

[Русская версия](ru/ci-github.md)

The public DPM repository runs Ruff, Mypy and the test suite on pull requests and on pushes to `main`. The test matrix covers Python 3.11, 3.12, 3.13 and 3.14. See the [CI workflow](../.github/workflows/ci.yml).

Publishing a stable GitHub Release triggers CI again. After it passes, the [image workflow](../.github/workflows/release-image.yml) checks the tag against the package version and source commit, publishes the `amd64` and `arm64` image to GHCR, and updates `latest` for the current release.

The distribution job checks Python 3.11 and 3.14 (latest available patch). It builds
with the minimum declared backend, then builds an isolated sdist and a wheel from
that sdist. The wheels must have matching DPM payloads and dependency/entry-point
metadata, the SPDX license expression and `py.typed`. The check also verifies the sdist license metadata and compares the paths and contents of its packaged files across the two builds. A clean runtime environment imports every DPM module and runs CLI
smokes outside the checkout, without dev or build dependencies.
The runtime includes the pinned Avro engine. Installed probes perform binary
reader/writer decoding with a new default and refuse invalid defaults and unknown
logical types; [the supported profile](avro.md) describes the implementation limits.
Installed commands then work from another directory on a real bare remote with an
arbitrary layout and schema filename: `init`, `check`, `publish`, a separate major, a
consumer migration, and refusals of a weaker SLA and a changed unit. The last decision
runs after the working files are deleted.

To repeat locally with either Python version, create a dedicated temporary venv:

```bash
python3.14 -m venv /tmp/dpm-build
/tmp/dpm-build/bin/python -m pip install --no-cache-dir -r ci/build-constraints.txt
/tmp/dpm-build/bin/python scripts/check_distribution.py
```

[`ci/build-constraints.txt`](../ci/build-constraints.txt) pins the build tools and
their Linux/macOS dependencies; it is not a lock for DPM runtime/dev dependencies.
The script passes it explicitly via build's `--dependency-constraints-txt` for
isolated backends, and tests declared backend lower bounds separately. Do not rely
on an outer-venv pin alone. Update constraints deliberately and rerun both versions.
Optional `--report /path/to/report.json` records exact versions, artifact hashes and
the installed module origin. All builds/installations and the script's pip cache
use temporary directories; the source tree and the caller's environment are left
unchanged. Constraints use simple exact pins; markers, extras and URLs are rejected.

## Validate files in your own GitHub repository

After checking out your contract repository, add these job steps to install the released CLI and validate the `manifests/` directory. This example checks the manifest files. Protected contract publication is available through the [self-managed GitLab integration](ci-gitlab.md).

```yaml
- run: pip install "dpm @ git+https://github.com/open-dpm/dpm.git@v0.4.0"
- run: dpm check --contracts manifests
```
