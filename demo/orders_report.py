"""Render only completed observations and DPM decisions from the current run."""

import os
from html import escape
from urllib.parse import urlsplit

from orders_history import json_file

TITLES = {"removal": "Remove the order amount", "nullable": "Add a sales channel",
          "major": "Rename the amount field in v2", "kopecks": "Send kopecks instead of rubles"}
PURPOSE = {"control": "Baseline", "registered": "After migration", "before": "Before migration",
           "preview": "Candidate preview", "compatibility": "Compatibility check"}


def link(url, label):
    return f'<a href="{escape(url, quote=True)}">{escape(label)}</a>'


def ci_links():
    links = {}
    for key in ("CI_PIPELINE_URL", "CI_JOB_URL", "CI_PROJECT_URL"):
        url = os.environ.get(key, "")
        if urlsplit(url).scheme in {"https", "http"} and urlsplit(url).netloc:
            links[key] = url.rstrip("/")
    return links


def next_action(report):
    if report["transition_allowed"]:
        return "Check what each consumer read after the change to its registered version."
    contract = report["contracts"][0]
    if report["release_allowed"]:
        return "A consumer can now move to the published version by updating its entry in the registry."
    if contract["minimum_bump"] == "minor":
        return f'Set the contract version to {contract["suggested_version"]} and run the check again.'
    codes = {f["code"] for check in report["checks"] for f in check["findings"]}
    if "conformance_missing_attribute" in codes:
        return "Restore the required order amount. To rename it in a separate v2, map the new name to the amount required by order@1."
    if "canonical_unit_mismatch" in codes:
        return "Keep the amount in rubles. The shared order model (order@1) requires that unit for these orders."
    return "Keep the meaning and required fields of v1. Propose a separate major version for an incompatible change."


def step_html(path, step):
    report = step["report"]
    status = "Release blocked"
    if report["release_allowed"]:
        status = "Version published"
    elif report["transition_allowed"]:
        status = "Consumer migration registered"
    evidence = []
    for contract in report["contracts"]:
        evidence.append(f'Minimum version change · {contract["minimum_bump"].upper()}')
        evidence.extend(f["message"] for f in contract["findings"])
        evidence.extend(contract.get("reasons", []))
        if contract.get("lifecycle") == "new_major":
            evidence.append(f'Previous version · {contract["predecessor"]["version"]}')
    evidence.extend(f["message"] for c in report["checks"] for f in c["findings"])
    evidence.extend(f["message"] for f in report["findings"])
    root = f'{path}/{step["path"]}/'
    links = [link(root + "commit.patch", "Commit " + step["head"][:10]), link(root + "dpm.json", "DPM decision")]
    if report["status"] == "passed":
        links.append(link(root + "published.json", "Published versions"))
    reasons = "".join(f"<li>{escape(message)}</li>" for message in dict.fromkeys(evidence))
    color = "allow" if report["status"] == "passed" else "deny"
    return (f'<p><strong>{escape(step["title"])}</strong> · <b class="{color}">{status}</b></p>'
            f'<p>{escape(next_action(report))}</p><p>{" · ".join(links)}</p>'
            + (f'<details><summary>Why DPM made this decision</summary><ul>{reasons}</ul></details>' if reasons else ""))


def observation(path, row):
    if not row["read"]:
        result = f'{row["error"]} · {row["message"]}'
    elif row["consumer"] == "reporting":
        result = ", ".join(f"{value} {key}" for key, value in row["result"]["revenue"].items())
        result += f' · {row["result"]["orders"]} orders'
    else:
        result = ", ".join(f'{item["order"]} {item["amount"]} {item["currency"]} ({item["status"]})'
                           for item in row["result"])
    if row.get("channel"):
        result += " · channel=" + ", ".join("null" if v is None else str(v) for v in row["channel"])
    return (f'<tr><td>{escape(row["consumer"])}<br>{escape(row["reader"])}</td>'
            f'<td>{link(path + "/" + row["file"], row["file"])}<br>{PURPOSE[row["purpose"]]}</td>'
            f'<td>{escape(result)}</td></tr>')


def outcome(item):
    rows = item["readings"]
    if item["path"] == "removal":
        failed = ", ".join(r["consumer"] for r in rows if not r["read"])
        return f"The file is missing the required order amount. The affected readers ({failed}) could not read it."
    if item["path"] == "nullable":
        missing = next(r for r in rows if r["reader"] == "1.1.0" and r["file"] == "orders-v1.avro")
        value = "null" if missing["channel"][0] is None else str(missing["channel"][0])
        return f"The old reader read the new orders. The new reader returned {value} for the sales channel on older orders."
    if item["path"] == "major":
        registered = {r["consumer"]: r for r in rows if r["purpose"] == "registered"}
        amount = registered["customer_service"]["result"][0]
        return (f'Reporting uses {registered["reporting"]["reader"]}. Customer service uses '
                f'{registered["customer_service"]["reader"]} and sees {amount["amount"]} '
                f'{amount["currency"]} for order {amount["order"]}.')
    revenue = {r["purpose"]: r["result"]["revenue"]["RUB"] for r in rows if r["consumer"] == "reporting"}
    return f'Reporting read both files. Its total rose from {revenue["control"]} RUB to {revenue["preview"]} RUB.'


def render(out, started, base, results):
    ci = ci_links()
    json_file(out / "run.json", {"started_utc": started, "base": base, "ci": ci, "scenarios": results})
    pages = []
    for item in results:
        path = item["path"]
        decisions = "".join(step_html(path, s) for s in item["steps"])
        rows = "".join(observation(path, r) for r in item["readings"])
        pins = ", ".join(f'{k} {v} → {item["after"][k]}' for k, v in item["before"].items())
        pages.append(f'<section><h2>{TITLES[path]}</h2><p>{escape(outcome(item))}</p>{decisions}'
                     f'<p>Registered consumer versions · {escape(pins)}</p>'
                     f'<p>Available versions · {escape(", ".join(item["versions"]))}</p>'
                     f'<details><summary>What each consumer read</summary>'
                     f'<table><thead><tr><th>Consumer / version</th><th>Producer file</th>'
                     f'<th>Result</th></tr></thead><tbody>{rows}</tbody></table></details>'
                     f'<p>{link(path + "/readings.json", "Consumer results")} · '
                     f'{link(path + "/contracts.bundle", "Git history of the checked commits")}</p></section>')
    nav = [link("run.json", "Run data")]
    if "CI_PIPELINE_URL" in ci:
        nav.append(link(ci["CI_PIPELINE_URL"], "Pipeline"))
    if "CI_JOB_URL" in ci:
        nav.append(link(ci["CI_JOB_URL"] + "/artifacts/download", "Download job artifacts"))
    if "CI_PROJECT_URL" in ci and os.environ.get("CI_COMMIT_SHA"):
        nav.append(link(ci["CI_PROJECT_URL"] + "/-/commit/" + os.environ["CI_COMMIT_SHA"], "Source commit"))
    (out / "index.html").write_text(
        '<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width,initial-scale=1"><title>Orders · DPM decisions</title><style>'
        'body{font:16px/1.5 system-ui,sans-serif;color:#172f3b;background:#fbfaf7;max-width:64rem;'
        'margin:auto;padding:2rem}section{border-top:2px solid #cad2ce;margin-top:2rem}'
        'a{color:#18586a}table{border-collapse:collapse;width:100%}td,th{text-align:left;'
        'padding:.5rem;border-bottom:1px solid #cbd5cf;overflow-wrap:anywhere} .allow{color:#206348}'
        '.deny{color:#983927}summary{cursor:pointer} @media(max-width:600px){body{padding:.7rem}'
        'td,th{padding:.2rem;font-size:.85rem}}</style><main><h1>Orders · DPM decisions</h1>'
        f'<p>{escape(started)} · Starting version 1.0.0 · {escape(base[:12])}</p>'
        '<p>Each scenario has its own Git history. Reporting and customer service read synthetic Avro files from the producer.</p>'
        f'<nav>{" · ".join(nav)}</nav>{"".join(pages)}</main></html>', encoding="utf-8")
