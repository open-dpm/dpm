"""Shell guards for the protected GitLab runners and the server hook.

The platform team installs the generated scripts; they must not come from the
contract repository, whose authors could change them.
"""

from __future__ import annotations

import shlex
from pathlib import Path

SOURCE_GUARD = ('test "${GIT_STRATEGY-}" = none && test "${GIT_SUBMODULE_STRATEGY-}" = none '
                '|| { echo DPM_source_override_refused; exit 1; }')


def job_guard(kind: str) -> str:
    condition = '-z "${DPM_PUBLISH_TOKEN-}"' if kind == "preview" else '-n "${DPM_PUBLISH_TOKEN-}"'
    return SOURCE_GUARD + f"\ntest {condition} || {{ echo DPM_credential_scope_refused; exit 1; }}"


def runner_scripts(kind: str, *, builds_root: str = "/home/dpm-job/builds", python: str = "/usr/bin/python3") -> dict:
    code = r'''import json,os,pathlib
root=pathlib.Path(os.environ['DPM_EXPECTED_BUILDS_ROOT']).resolve()
project=pathlib.Path(os.environ['CI_PROJECT_DIR']).resolve()
if project==root or not project.is_relative_to(root):
 raise SystemExit('DPM build directory refused')
project.mkdir(parents=True,exist_ok=True)
data={'status':'cannot_validate','stage':'job_incomplete','mode':os.environ['DPM_REPORT_MODE'],'source_commit':os.environ.get('CI_COMMIT_SHA')}
fd=os.open(project/'dpm-report.json',os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'w') as f:
 json.dump(data,f,sort_keys=True); f.write('\n')
'''
    compile(code, "<trusted-job-report-initializer>", "exec")
    command = (f"DPM_EXPECTED_BUILDS_ROOT={shlex.quote(builds_root)} DPM_REPORT_MODE={shlex.quote(kind)} "
               f"{shlex.quote(python)} -I -S -B -c {shlex.quote(code)} || exit 1")
    return {"pre_get_sources_script": command + "\n" + SOURCE_GUARD,
            "pre_build_script": command + "\n" + job_guard(kind)}


def transport_launcher(runtime: Path, web_config: Path, git_config: Path,
                       *, python: str = "/usr/bin/python3") -> bytes:
    """Select an explicitly configured quarantine profile by server protocol."""
    values = " ".join(f'{key}="${{{key}-}}"' for key in ["GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GL_REPOSITORY", "GL_PROJECT_PATH", "GL_ID", "GL_PROTOCOL"])
    command = " ".join(shlex.quote(str(value)) for value in [python, "-I", "-S", "-B", runtime / "gate.py"])
    script = ("#!/bin/sh\ncase \"${GL_PROTOCOL-}\" in\n"
              f"http|ssh) dpm_config={shlex.quote(str(git_config))} ;;\n"
              f"web) dpm_config={shlex.quote(str(web_config))} ;;\n"
              "*) echo 'GL-HOOK-ERR: DPM refuses: unexpected_protocol'; exit 1 ;;\nesac\n"
              f'exec /usr/bin/env -i {values} {command} "$dpm_config"\n')
    return script.encode()
