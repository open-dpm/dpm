# GitHub Actions

GitHub Actions is used for the public repository [open-dpm/dpm](https://github.com/open-dpm/dpm): PR checks, Community Profile, Dependabot.

Workflow: [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)

The distribution job checks Python 3.11 and 3.14 (latest available patch). It builds
with the minimum declared backend, then builds an isolated sdist and a wheel from
that sdist. The wheels must have matching DPM payloads and dependency/entry-point
metadata, the SPDX license expression and `py.typed`; sdist license metadata is
checked too. A clean runtime environment imports every DPM module and runs CLI
smokes outside the checkout, without dev or build dependencies.
The runtime includes the pinned Avro engine. Installed probes perform binary
reader/writer decoding with a new default and refuse invalid defaults and unknown
logical types; [the supported profile](avro.md) describes the implementation limits.
Installed snapshot checks use a real Git repository with an arbitrary catalogue
layout and schema filename, then delete its working files. They run the change
producer, five snapshot commands and three bound-report consumers from another
directory.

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

For your manifests repository:

```yaml
- run: pip install "dpm @ git+https://github.com/open-dpm/dpm.git@main"
- run: dpm validate --all
```
