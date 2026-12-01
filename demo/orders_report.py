"""Render only completed observations and DPM decisions from the current run."""

import os
from html import escape
from urllib.parse import urlsplit

from orders_history import json_file

TITLES = {"removal": "Удалили сумму", "nullable": "Добавили канал продаж",
          "major": "Перенесли сумму в поле amount", "kopecks": "Передали копейки вместо рублей"}
PURPOSE = {"control": "Контроль", "registered": "После перехода", "before": "До перехода",
           "preview": "Проба кандидата", "compatibility": "Проверка совместимости"}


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
        return "Проверить чтение на новых регистрациях в таблице ниже."
    contract = report["contracts"][0]
    if report["release_allowed"]:
        return "Потребитель может перейти на опубликованную версию отдельным изменением реестра."
    if contract["minimum_bump"] == "minor":
        return f'Подтвердить версию {contract["suggested_version"]} и повторить проверку.'
    codes = {f["code"] for check in report["checks"] for f in check["findings"]}
    if "conformance_missing_attribute" in codes:
        return "Вернуть обязательную сумму. В отдельной v2 её можно переименовать, сохранив соответствие order@1."
    if "canonical_unit_mismatch" in codes:
        return "Передавать сумму в основной денежной единице. Эту единицу требует и корпоративный order@1."
    return "Сохранить смысл и обязательные поля v1. Для другого контракта предложить отдельную major-версию."


def step_html(path, step):
    report = step["report"]
    status = "Выпуск заблокирован"
    if report["release_allowed"]:
        status = "Версия опубликована"
    elif report["transition_allowed"]:
        status = "Переход зарегистрирован"
    evidence = []
    for contract in report["contracts"]:
        evidence.append(f'Требуемое изменение версии: {contract["minimum_bump"].upper()}')
        evidence.extend(f["message"] for f in contract["findings"])
        evidence.extend(contract.get("reasons", []))
        if contract.get("lifecycle") == "new_major":
            evidence.append(f'Предшественник: {contract["predecessor"]["version"]}')
    evidence.extend(f["message"] for c in report["checks"] for f in c["findings"])
    evidence.extend(f["message"] for f in report["findings"])
    root = f'{path}/{step["path"]}/'
    links = [link(root + "commit.patch", "Коммит " + step["head"][:10]), link(root + "dpm.json", "Решение DPM")]
    if report["status"] == "passed":
        links.append(link(root + "published.json", "Опубликованные версии"))
    reasons = "".join(f"<li>{escape(message)}</li>" for message in dict.fromkeys(evidence))
    color = "allow" if report["status"] == "passed" else "deny"
    return (f'<p><strong>{escape(step["title"])}</strong> · <b class="{color}">{status}</b></p>'
            f'<p>{escape(next_action(report))}</p><p>{" · ".join(links)}</p>'
            + (f'<details><summary>Основания DPM</summary><ul>{reasons}</ul></details>' if reasons else ""))


def observation(path, row):
    if not row["read"]:
        result = f'{row["error"]} · {row["message"]}'
    elif row["consumer"] == "reporting":
        result = ", ".join(f"{value} {key}" for key, value in row["result"]["revenue"].items())
        result += f' · заказов {row["result"]["orders"]}'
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
        return f"Обязательной суммы больше нет. Файл не смогли прочитать {failed}."
    if item["path"] == "nullable":
        missing = next(r for r in rows if r["reader"] == "1.1.0" and r["file"] == "orders-v1.avro")
        value = "null" if missing["channel"][0] is None else str(missing["channel"][0])
        return f"Старый reader прочитал новые заказы. Новый reader получил {value} для старых заказов."
    if item["path"] == "major":
        registered = {r["consumer"]: r for r in rows if r["purpose"] == "registered"}
        amount = registered["customer_service"]["result"][0]
        return (f'Отчётность читает {registered["reporting"]["reader"]}. Поддержка читает '
                f'{registered["customer_service"]["reader"]} и видит {amount["amount"]} '
                f'{amount["currency"]} в заказе {amount["order"]}.')
    revenue = {r["purpose"]: r["result"]["revenue"]["RUB"] for r in rows if r["consumer"] == "reporting"}
    return f'Оба файла прочитаны. Выручка изменилась с {revenue["control"]} до {revenue["preview"]} RUB.'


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
                     f'<p>Регистрации · {escape(pins)}</p>'
                     f'<p>Доступные версии · {escape(", ".join(item["versions"]))}</p>'
                     f'<details><summary>Что прочитала каждая программа</summary>'
                     f'<table><thead><tr><th>Потребитель / версия</th><th>Файл поставщика</th>'
                     f'<th>Что прочитали</th></tr></thead><tbody>{rows}</tbody></table></details>'
                     f'<p>{link(path + "/readings.json", "Результаты программ")} · '
                     f'{link(path + "/contracts.bundle", "История Git с проверенными коммитами")}</p></section>')
    nav = [link("run.json", "Данные прогона")]
    if "CI_PIPELINE_URL" in ci:
        nav.append(link(ci["CI_PIPELINE_URL"], "Pipeline"))
    if "CI_JOB_URL" in ci:
        nav.append(link(ci["CI_JOB_URL"] + "/artifacts/download", "Архив job"))
    if "CI_PROJECT_URL" in ci and os.environ.get("CI_COMMIT_SHA"):
        nav.append(link(ci["CI_PROJECT_URL"] + "/-/commit/" + os.environ["CI_COMMIT_SHA"], "Код прогона"))
    (out / "index.html").write_text(
        '<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" '
        'content="width=device-width,initial-scale=1"><title>Orders · решения DPM</title><style>'
        'body{font:16px/1.5 system-ui,sans-serif;color:#172f3b;background:#fbfaf7;max-width:64rem;'
        'margin:auto;padding:2rem}section{border-top:2px solid #cad2ce;margin-top:2rem}'
        'a{color:#18586a}table{border-collapse:collapse;width:100%}td,th{text-align:left;'
        'padding:.5rem;border-bottom:1px solid #cbd5cf;overflow-wrap:anywhere} .allow{color:#206348}'
        '.deny{color:#983927}summary{cursor:pointer} @media(max-width:600px){body{padding:.7rem}'
        'td,th{padding:.2rem;font-size:.85rem}}</style><main><h1>Orders · решения DPM</h1>'
        f'<p>{escape(started)} · Общая исходная версия 1.0.0 · {escape(base[:12])}</p>'
        '<p>Четыре независимые истории Git. Программы читают синтетические Avro-файлы поставщика.</p>'
        f'<nav>{" · ".join(nav)}</nav>{"".join(pages)}</main></html>', encoding="utf-8")
