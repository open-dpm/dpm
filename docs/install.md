# Install DPM in a closed network

[Русская версия](ru/install.md)

For the platform team. You need GitLab, a runner with Docker or Kubernetes, and an image registry. Nothing is installed on the GitLab server, and no root access to it is needed. Internet access is not required.

## What the kit contains

| File | Purpose |
| --- | --- |
| `dpm-VERSION-image-amd64.tar.gz`, `…-arm64.tar.gz` | Image for the runners; you need the one that matches their processor |
| `dpm.yml` | Ready GitLab pipeline |
| `dpm-VERSION-source.tar.gz` | Source of this version, documentation and examples |
| `install.md`, `install.ru.md` | This guide in English and Russian |
| `LICENSE`, `NOTICE` | Terms of use |
| `VERSION`, `SHA256SUMS` | Version, commit and checksums |

To build the kit yourself, run [`scripts/build_offline_kit.sh`](../scripts/build_offline_kit.sh) on a computer with internet access.

## 1. Load the image

Replace `VERSION` with the value from the `VERSION` file, and the registry address with your own.

```bash
sha256sum -c SHA256SUMS
docker load -i dpm-VERSION-image-amd64.tar.gz
docker run --rm --network none dpm:VERSION-amd64 dpm --help
docker tag dpm:VERSION-amd64 registry.example.com/platform/dpm:VERSION
docker push registry.example.com/platform/dpm:VERSION
```

The runner must be able to pull from this registry. The process in the image runs without root, with UID 10001.

## 2. Create a project for the rules

Create a separate project, for example `platform/dpm-checks`. Put `dpm.yml` into it and set `DPM_IMAGE` to the address of the image. Only the platform team should be able to change this project. Everyone who opens merge requests (MRs) in contract projects needs to read it. GitLab does not let project token bots read another project: for automated MRs, use a token of a group that contains both projects.

A separate project keeps the author of a contract from switching off the check in the same MR.

## 3. Create a project for the contracts

1. Create an empty project, for example `data/contracts`, without a README.
2. Open **Settings → CI/CD → General pipelines** and set **CI/CD configuration file** to `dpm.yml@platform/dpm-checks:main`. Do this before the first push.
3. Create the layout in an empty clone of the project:

```bash
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:/work" registry.example.com/platform/dpm:VERSION dpm init
git add . && git commit -m "Add DPM layout" && git push origin main
```

The first pipeline fails at `dpm:publish`, because there is no token and no release history yet. This is expected.

4. Configure the project:

| Section | Value |
| --- | --- |
| **Settings → Merge requests → Merge method** | Merge commit with semi-linear history |
| **Settings → Merge requests → Merge checks** | Pipelines must succeed; do not treat skipped pipelines as successful |
| **Settings → Repository → Protected branches** | `main`: nobody may push, merge by your rules. `dpm-published`: only Maintainers may push |
| **Settings → Repository → Protected tags** | `dpm/*`: only Maintainers may create |
| **Settings → Access tokens** | Project token: Maintainer role, `write_repository` scope |
| **Settings → CI/CD → Variables** | `DPM_PUBLISH_TOKEN` with this token, Masked and Protected |

Semi-linear history matters: when `main` has moved on, GitLab asks for a rebase and the check runs again. Watch the token's expiry date: publication stops after it.

## 4. Start the release history

Open the first pipeline in **Build → Pipelines** and run the job `dpm:init` by hand. This is done once. Then retry `dpm:publish`; it must pass.

## 5. Verify the installation

1. On a new branch, create a contract: `dpm init demo/orders --team demo --email demo@example.com`. Open an MR. The job `dpm:release-check` must pass.
2. Merge the MR. The job `dpm:publish` creates the tag `dpm/releases/…/1.0.0`.
3. On a new branch, rename a field in `schema.avsc` and open an MR. The job must fail, and `dpm-report.json` must contain `"minimum_bump": "major"`.

If the third MR passes, the check is not working: verify the path of the pipeline file.

## Common errors

| Message | What to do |
| --- | --- |
| `Project … not found or access denied` | Give the author of the MR read access to `platform/dpm-checks`. Without it the check does not start and the MR cannot be merged |
| `SSL certificate problem` | Set the root certificate in the runner's `tls-ca-file`; `dpm.yml` passes it to Git |
| `Add the protected CI/CD variable DPM_PUBLISH_TOKEN` | Add the variable and check that `main` is protected |
| `publication history is not initialized` | Run `dpm:init` |
| `release inventory disagrees with checkpoint` | Someone created or deleted a release tag by hand. Do not publish anything until you find the cause |
| `conflict` during the merge | Update the branch from `main` |

## Update

Load the new image and change `DPM_IMAGE` in `platform/dpm-checks`. The release history stays in the contracts project. Try the new version on a copy of the project first.

## What has been tested

This procedure was completed on GitLab CE and Runner 18.2.2 (ARM64) with Docker: starting the history, a release, a refused breaking change, an outdated branch and attempts by a Developer to bypass the rules. The image was loaded into the runner's Docker directly. A private registry, HTTPS with a private certificate authority and Kubernetes runners were not tested separately.

## Limits of this setup

Ordinary GitLab settings enforce the check. A user with the Maintainer role can change the settings or bypass the rules. If that is not acceptable, you need [the check on the GitLab server itself](ci-gitlab.md#protected-gate-on-the-server).
