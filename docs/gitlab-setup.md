# Mirror DPM into your GitLab

How to bring the DPM project from GitHub into your own GitLab once, and how to pull future
versions later. Done once by the owner/administrator of the target group.

Replace `gitlab.example.com` with your GitLab host and the `data` group with your own.

---

## Part 1. First import (via the GitLab UI, ~2 minutes)

1. In GitLab: **New project → Import project → Repository by URL**.
2. Fill in:
   - **Git repository URL:** `https://github.com/open-dpm/dpm.git`
   - **Project slug:** `dpm`
   - **Project URL (namespace):** `data`
   - Visibility: Internal (or Private).
3. Click **Create project**.

GitLab copies the whole repository, branches and tags. It is now available at
`gitlab.example.com/data/dpm` — your internal DPM that domain repositories will rely on.

> Import-by-URL copies the repository **once**. Automatic updates are a GitLab Premium feature
> (pull mirroring), so on the free tier new versions are pulled manually — see Part 2.

---

## Part 2. Pull new versions from GitHub

When a new DPM release appears on GitHub (e.g. `v0.3.1`), bring it into GitLab. Run this from
any machine with `git` installed.

**Set up once** — clone *your* GitLab repo and add GitHub as the upstream source:
```bash
git clone https://gitlab.example.com/data/dpm.git
cd dpm
git remote add upstream https://github.com/open-dpm/dpm.git
```
What this means: your local repo now has two remotes (named addresses) — `origin` = your GitLab
(where you push to, because you cloned it), `upstream` = GitHub (where you pull from). The names
are arbitrary labels.

**Each time a new version is out:**
```bash
git pull --ff-only upstream main --tags   # update local main from GitHub, and fetch its tags
git push origin main --tags               # push them to your GitLab
```

That's it — `data/dpm` now has the new commits and tags.

> Use `pull`, not `fetch`: `fetch` would update only the remote-tracking ref and leave your local
> `main` behind, so `push` would send nothing new. `--ff-only` keeps it a clean fast-forward — if
> someone accidentally committed to the mirror it fails loudly instead of making a merge mess (the
> mirror should only ever receive commits from upstream).

---

## Part 3. Cut a release inside GitLab (optional)

So domains can pin to a specific version, create a Release in GitLab:

1. `data/dpm` → **Deploy → Releases → New release**.
2. **Tag name:** pick an already-synced tag, e.g. `v0.3.1`.
3. Title = the same version; copy the notes from `CHANGELOG.md`.
4. **Create release**.

Domains can now reference `ref: v0.3.1` in their CI.

---

## Part 4. Use the mirrored release

For local checks with a GitLab mirror, install a specific tag in a Python virtual environment:

```sh
python -m pip install "dpm @ git+https://gitlab.example.com/data/dpm.git@v0.3.1"
```

The project also publishes a CLI image at `ghcr.io/open-dpm/dpm:0.3.1`. A mirror with its own GitLab Container Registry can protect its release tag pattern and run the repository's `build:image` tag pipeline to build `$CI_REGISTRY_IMAGE:v0.3.1`. Importing an existing tag alone does not run the job.

## Part 5. Enable release checks in a domain repository

The platform team installs the gate, pins the reviewed CI configuration to a commit in a separately controlled project, and assigns separate runners for MR checks and protected publication. See the [GitLab integration guide](ci-gitlab.md) for the setup and scope. Domain authors then propose contract changes through merge requests.
