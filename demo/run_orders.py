"""Run the four orders scenarios. See README.md for inputs and evidence."""

import argparse
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml
from orders_history import (
    DEMO,
    PRODUCT,
    History,
    baseline,
    git,
    isolate_git,
    json_file,
    registry,
    require,
    yaml_file,
)
from orders_readers import observe, produce, read_orders
from orders_report import render

from dpm.release_history import ReleaseHistory


def change_version(path, version, kind, description):
    manifest = yaml.safe_load(path.read_text())
    manifest["manifest_version"] = version
    entry = dict(manifest["changelog"][0], version=version, changes=[
        {"type": kind, "description": description}], breaking=False)
    manifest["changelog"].insert(0, entry)
    yaml_file(path, manifest)


class Scenario:
    def __init__(self, history, out):
        self.history, self.out = history, out
        self.v1 = history.repo / "contracts/orders/v1"
        self.readings, self.steps = [], []
        self.start_pins = history.pins()
        self.out.mkdir()
        self.old = history.schema("1.0.0")
        self.produce("orders-v1", self.old, "total_amount")

    def produce(self, name, schema, field, **options):
        produce(self.out / f"{name}.avro", schema, field, **options)

    def read(self, consumer, file, schema, version, field, purpose):
        result = observe(consumer, self.out / f"{file}.avro", schema, field)
        self.readings.append(dict(result, reader=version, purpose=purpose))
        return result

    def decide(self, name, title):
        head, report = self.history.decide(title, self.out / name)
        self.steps.append({"path": name, "title": title, "head": head, "report": report})
        return report

    def finish(self):
        json_file(self.out / "readings.json", self.readings)
        git(self.history.repo, "bundle", "create", self.out / "contracts.bundle", "--branches", "--tags")
        git(self.history.repo, "bundle", "verify", self.out / "contracts.bundle")
        return {"path": self.out.name, "steps": self.steps, "readings": self.readings,
                "before": self.start_pins, "after": self.history.pins(),
                "versions": [i.version for i in ReleaseHistory(self.history.remote).identities()
                             if i.product == PRODUCT]}


def refusal(report, code):
    codes = {issue["code"] for item in report["contracts"] for issue in item["findings"]}
    require(not report["release_allowed"] and not report["candidate_releases"] and code in codes,
            f"expected refusal {code}, got {codes}")


def removal(s):
    schema = json.loads((s.v1 / "schema.avsc").read_text())
    schema["fields"] = [f for f in schema["fields"] if f["name"] != "total_amount"]
    json_file(s.v1 / "schema.avsc", schema)
    # Remove the measurement declaration as well so that the candidate parses
    # and DPM can evaluate the loss of a required canonical field.
    path = s.v1 / "semantics.yml"
    semantics = yaml.safe_load(path.read_text())
    del semantics["measurements"]["total_amount"]
    yaml_file(path, semantics)
    change_version(s.v1 / "manifest.yaml", "1.0.1", "changed", "Remove total_amount")
    decision = s.decide("remove", "Удалить обязательную сумму из v1")
    refusal(decision, "requires_new_major")
    require(any(f["code"] == "conformance_missing_attribute" and "total_amount" in f["message"]
                for c in decision["checks"] for f in c["findings"]),
            "missing canonical refusal")
    s.produce("orders-without-amount", schema, None)
    rows = read_orders(s.out / "orders-without-amount.avro", schema)
    require([r["order_id"] for r in rows] == ["O-1", "O-2"] and all("total_amount" not in r for r in rows),
            "producer could not decode its own candidate file")
    for who in s.start_pins:
        control = s.read(who, "orders-v1", s.old, "1.0.0", "total_amount", "control")
        require(control["read"], "published v1 control unreadable")
        result = s.read(who, "orders-without-amount", s.old, "1.0.0", "total_amount", "preview")
        require(not result["read"] and "total_amount" in result["message"], "expected missing amount")


def nullable(s):
    schema = json.loads((s.v1 / "schema.avsc").read_text())
    schema["fields"].append({"name": "channel", "type": ["null", "string"], "default": None})
    for step, version in [("patch", "1.0.1"), ("minor", "1.1.0")]:
        if step == "minor":
            git(s.history.repo, "switch", "-qc", "minor", "main")
        json_file(s.v1 / "schema.avsc", schema)
        change_version(s.v1 / "manifest.yaml", version, "added", "Add nullable sales channel")
        decision = s.decide(step, f"Добавить channel с версией {version}")
        require(decision["contracts"][0]["minimum_bump"] == "minor", "expected MINOR policy")
        if step == "patch":
            refusal(decision, "insufficient_bump")
        else:
            require(decision["release_allowed"], "correct MINOR refused")
    new = s.history.schema("1.1.0")
    s.produce("orders-minor", new, "total_amount", channel=True)
    for who in s.start_pins:
        old_reads_new = s.read(who, "orders-minor", s.old, "1.0.0", "total_amount", "compatibility")
        new_reads_old = s.read(who, "orders-v1", new, "1.1.0", "total_amount", "compatibility")
        control = s.read(who, "orders-minor", new, "1.1.0", "total_amount", "control")
        require(old_reads_new["channel"] == [] and new_reads_old["channel"] == [None, None]
                and control["channel"] == ["web", "web"], "Avro reader projection/default mismatch")
        require(old_reads_new["result"] == new_reads_old["result"] == control["result"],
                "business output changed with nullable channel")


def major(s):
    dest = s.v1.parent / "v2"
    shutil.copytree(DEMO / "contracts/orders/v2", dest)
    before = ReleaseHistory(s.history.remote).evidence()["releases"]
    decision = s.decide("release", "Опубликовать v2 с полем amount рядом с v1")
    require(decision["release_allowed"] and decision["contracts"][0]["lifecycle"] == "new_major",
            "separate v2 was not released")
    require(decision["contracts"][0]["semantics"]["state"] == "preserved", "v2 meaning changed")
    source_manifest = yaml.safe_load((dest / "manifest.yaml").read_text())
    require(source_manifest["metadata"]["conforms_to"] == [{"entity": "order@1", "rename": {
        "created_at": "placed_at", "total_amount": "amount"}}], "v2 must preserve both canonical mappings")
    after = ReleaseHistory(s.history.remote).evidence()["releases"]
    require(all(item in after for item in before), "old release identity or contents changed")
    require(s.history.pins() == s.start_pins, "release moved a consumer pin")
    new = s.history.schema("2.0.0")
    s.produce("orders-v2", new, "amount")
    incompatible = s.read("reporting", "orders-v2", s.old, "1.0.0", "total_amount", "compatibility")
    require(not incompatible["read"] and "total_amount" in incompatible["message"],
            "old reader unexpectedly accepted v2")
    reference = s.read("customer_service", "orders-v1", s.old, "1.0.0", "total_amount", "before")
    yaml_file(s.history.repo / "consumers.yml", registry(True))
    migration = s.decide("migration", "Перевести поддержку на опубликованную v2")
    require(migration["transition_allowed"] and not migration["candidate_releases"], "pin move failed")
    pins = s.history.pins()
    require(pins == {"reporting": "1.0.0", "customer_service": "2.0.0"}, "unexpected pins")
    rpt = s.read("reporting", "orders-v1", s.history.schema(pins["reporting"]), pins["reporting"],
                 "total_amount", "registered")
    support = s.read("customer_service", "orders-v2", s.history.schema(pins["customer_service"]),
                     pins["customer_service"], "amount", "registered")
    require(rpt["result"]["revenue"] == {"RUB": "200.00"} and support["result"] == reference["result"],
            "published versions did not preserve business amounts")


def kopecks(s):
    path = s.v1 / "semantics.yml"
    semantics = yaml.safe_load(path.read_text())
    semantics["measurements"]["total_amount"]["scale"] = "0.01"
    yaml_file(path, semantics)
    change_version(s.v1 / "manifest.yaml", "1.0.1", "changed", "Represent RUB in kopecks")
    decision = s.decide("scale", "Передавать копейки вместо рублей внутри v1")
    refusal(decision, "requires_new_major")
    require(any(f["code"] == "canonical_unit_mismatch" and f["check"] == "semantics"
                for check in decision["checks"] for f in check["findings"]),
            "missing corporate order@1 unit refusal")
    require(decision["contracts"][0]["semantics"]["minimum_bump"] == "major", "missing semantic reason")
    require(git(s.history.repo, "rev-parse", "main:contracts/orders/v1/schema.avsc") ==
            git(s.history.repo, "rev-parse", "HEAD:contracts/orders/v1/schema.avsc"), "Avro bytes changed")
    s.produce("orders-kopecks", s.old, "total_amount", factor=100)
    for who in s.start_pins:
        reference = s.read(who, "orders-v1", s.old, "1.0.0", "total_amount", "control")
        wrong = s.read(who, "orders-kopecks", s.old, "1.0.0", "total_amount", "preview")
        if who == "reporting":
            pair = [item["result"]["revenue"]["RUB"] for item in (reference, wrong)]
            require(pair == ["200.00", "20000.00"], "revenue mismatch was not observed")
        else:
            pair = [item["result"][0]["amount"] for item in (reference, wrong)]
            require(pair == ["125.50", "12550.00"], "support mismatch was not observed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for report and artifacts")
    out = parser.parse_args().output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    isolate_git()
    started = datetime.now(UTC).isoformat(timespec="seconds")
    with TemporaryDirectory(prefix="dpm-orders-") as temp:
        root = Path(temp)
        seed, policy, base = baseline(root)
        results = []
        for case in (removal, nullable, major, kopecks):
            s = Scenario(History(root / case.__name__, seed, policy), out / case.__name__)
            require(git(s.history.repo, "rev-parse", "main") == base, "scenario has wrong baseline")
            case(s)
            results.append(s.finish())
            print(f"{case.__name__} OK", flush=True)
    render(out, started, base, results)
    print(out / "index.html")


if __name__ == "__main__":
    main()
