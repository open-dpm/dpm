"""Synthetic Avro producer and the two independent business consumers."""

import json
from datetime import UTC, datetime
from decimal import Decimal

from avro.datafile import DataFileReader, DataFileWriter
from avro.errors import SchemaResolutionException
from avro.io import DatumReader, DatumWriter
from avro.schema import parse


def produce(path, schema, amount_field, *, factor=1, channel=False):
    with DataFileWriter(path.open("wb"), DatumWriter(), parse(json.dumps(schema))) as writer:
        for number, amount, status in [(1, 125.50, "paid"), (2, 74.50, "shipped")]:
            record = {
                "order_id": f"O-{number}", "customer_id": f"C-{number}", "currency": "RUB",
                "placed_at": datetime(2026, 11, 1, 12, number, tzinfo=UTC),
                "status": status,
            }
            if amount_field:
                record[amount_field] = amount * factor
            if channel:
                record["channel"] = "web"
            writer.append(record)


def read_orders(path, reader_schema):
    schema = parse(json.dumps(reader_schema))
    with path.open("rb") as stream, DataFileReader(stream, DatumReader(readers_schema=schema)) as rows:
        return list(rows)


def reporting(rows, amount_field):
    totals = {}
    for row in rows:
        currency = row["currency"]
        totals[currency] = totals.get(currency, Decimal(0)) + Decimal(str(row[amount_field]))
    return {"orders": len(rows), "revenue": {key: f"{value:.2f}" for key, value in totals.items()}}


def customer_service(rows, amount_field):
    return [{"order": row["order_id"], "status": row["status"], "currency": row["currency"],
             "amount": f"{Decimal(str(row[amount_field])):.2f}"} for row in rows]


def observe(consumer, path, schema, amount_field):
    try:
        rows = read_orders(path, schema)
    except SchemaResolutionException as error:
        return {"consumer": consumer, "file": path.name, "read": False,
                "error": type(error).__name__, "message": str(error).splitlines()[0]}
    program = {"reporting": reporting, "customer_service": customer_service}[consumer]
    return {"consumer": consumer, "file": path.name, "read": True,
            "result": program(rows, amount_field),
            "channel": [row.get("channel") for row in rows] if rows and "channel" in rows[0] else []}
