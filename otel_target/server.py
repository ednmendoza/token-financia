"""Dedicated OTEL ingest target.

Runs as its own FastAPI app on port 8002 (supervised separately). Accepts both
our simplified JSON envelope (`POST /v1/ingest`) AND the standard OTLP/HTTP
protobuf format (`POST /v1/metrics`) so a real Claude Code CLI configured with
`OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf` can target it directly.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field

try:
    from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
        ExportMetricsServiceRequest,
    )
    OTLP_PROTOBUF_AVAILABLE = True
except ImportError:  # pragma: no cover
    OTLP_PROTOBUF_AVAILABLE = False

# Reuse the shared pricing utility from the backend dir
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
from pricing import compute_cost  # noqa: E402

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

mongo_url = os.environ["MONGO_URL"]
db_name = os.environ["DB_NAME"]

client = AsyncIOMotorClient(mongo_url)
db = client[db_name]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s otel-target :: %(message)s")
logger = logging.getLogger("otel-target")

app = FastAPI(title="OTEL Ingest Target", version="1.0.0")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class OtelMetric(BaseModel):
    metric_name: str
    value: float
    attributes: dict[str, Any] = Field(default_factory=dict)
    timestamp: str | None = None


class OtelBatch(BaseModel):
    resource_attributes: dict[str, Any] = Field(default_factory=dict)
    metrics: list[OtelMetric]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------
@app.get("/")
async def root():
    return {
        "service": "otel-target",
        "version": "1.0.0",
        "protocols": ["json", "otlp/http+protobuf" if OTLP_PROTOBUF_AVAILABLE else "json-only"],
        "endpoints": {
            "json": "POST /v1/ingest",
            "otlp_protobuf": "POST /v1/metrics" if OTLP_PROTOBUF_AVAILABLE else None,
            "health": "GET /healthz",
        },
        "expected_metrics": ["claude_code.token.usage", "claude_code.cost.usage"],
    }


@app.get("/healthz")
async def health():
    try:
        await db.command("ping")
        return {"status": "ok", "mongo": "up"}
    except Exception as e:  # pragma: no cover
        raise HTTPException(status_code=503, detail=f"mongo down: {e}")


async def _record_raw(protocol: str, body: bytes, parsed_event_ids: list[str] | None = None, summary: dict | None = None) -> str:
    """Persist the raw OTEL payload for replayability/audit before/after parsing."""
    raw_id = str(uuid.uuid4())
    doc = {
        "id": raw_id,
        "protocol": protocol,
        "received_at": now_iso(),
        "byte_count": len(body or b""),
        "payload": body.decode("utf-8", errors="replace") if protocol == "json" else body.hex(),
        "parsed_event_ids": parsed_event_ids or [],
        "summary": summary or {},
    }
    await db.otel_raw.insert_one(doc)
    return raw_id


@app.post("/v1/ingest")
async def ingest(request: Request):
    """Accept a batch of Claude Code OTLP-style metrics (JSON envelope)."""
    body = await request.body()
    raw_id = await _record_raw("json", body)

    try:
        import json as _json
        parsed = _json.loads(body) if body else {}
        batch = OtelBatch(**parsed)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid JSON envelope: {e}")
    grouped: dict[tuple, dict] = {}
    accepted = 0
    skipped = 0

    res = batch.resource_attributes or {}
    res_email = res.get("user.email") or res.get("enduser.id")
    res_dept = res.get("department")

    for m in batch.metrics:
        attrs = {**res, **(m.attributes or {})}
        email = attrs.get("user.email") or attrs.get("enduser.id") or res_email
        if not email:
            skipped += 1
            continue
        user = await db.users.find_one({"email": email})
        if not user:
            skipped += 1
            continue

        model = attrs.get("model") or "claude-sonnet-4-5"
        session_id = attrs.get("session.id") or str(uuid.uuid4())
        ts = m.timestamp or now_iso()
        bucket_key = (user["id"], session_id, model, ts[:13])

        evt = grouped.setdefault(
            bucket_key,
            {
                "id": str(uuid.uuid4()),
                "user_id": user["id"],
                "manager_id": user["manager_id"],
                "group_id": user["group_id"],
                "department_id": user["department_id"],
                "model": model,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "cache_creation_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "source": "OTEL",
                "session_id": session_id,
                "timestamp": ts,
                "otel_department": res_dept,
                "received_by": "otel-target:8002",
            },
        )

        if m.metric_name == "claude_code.token.usage":
            tok_type = (attrs.get("type") or "").lower()
            v = int(m.value)
            if tok_type == "input":
                evt["input_tokens"] += v
            elif tok_type == "output":
                evt["output_tokens"] += v
            elif tok_type in ("cacheread", "cache_read"):
                evt["cache_read_tokens"] += v
            elif tok_type in ("cachecreation", "cache_creation"):
                evt["cache_creation_tokens"] += v
            else:
                evt["input_tokens"] += v
        elif m.metric_name == "claude_code.cost.usage":
            evt["cost_usd"] += float(m.value)
        accepted += 1

    docs = []
    for evt in grouped.values():
        evt["total_tokens"] = (
            evt["input_tokens"]
            + evt["output_tokens"]
            + evt["cache_read_tokens"]
            + evt["cache_creation_tokens"]
        )
        if evt["cost_usd"] <= 0 and evt["total_tokens"] > 0:
            evt["cost_usd"] = compute_cost(
                evt["model"],
                evt["input_tokens"],
                evt["output_tokens"],
                evt["cache_read_tokens"],
                evt["cache_creation_tokens"],
            )
        docs.append(evt)

    if docs:
        await db.usage_events.insert_many(docs)

    event_ids = [d["id"] for d in docs]
    await db.otel_raw.update_one(
        {"id": raw_id},
        {"$set": {"parsed_event_ids": event_ids, "summary": {"accepted": accepted, "skipped": skipped, "events_written": len(docs)}}},
    )

    return {
        "accepted_metrics": accepted,
        "skipped": skipped,
        "events_written": len(docs),
        "receiver": "otel-target:8002",
        "raw_audit_id": raw_id,
    }


@app.on_event("shutdown")
async def on_shutdown():
    client.close()


# ---------------------------------------------------------------------------
# Real OTLP/HTTP protobuf endpoint
# ---------------------------------------------------------------------------
def _kv_to_dict(kvs) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for kv in kvs or []:
        v = kv.value
        if v.HasField("string_value"):
            out[kv.key] = v.string_value
        elif v.HasField("int_value"):
            out[kv.key] = v.int_value
        elif v.HasField("double_value"):
            out[kv.key] = v.double_value
        elif v.HasField("bool_value"):
            out[kv.key] = v.bool_value
        else:
            out[kv.key] = str(v)
    return out


def _data_points(metric) -> list:
    """Return data points across all OTLP metric variants we care about."""
    kind = metric.WhichOneof("data")
    if kind == "sum":
        return list(metric.sum.data_points)
    if kind == "gauge":
        return list(metric.gauge.data_points)
    if kind == "histogram":
        return list(metric.histogram.data_points)
    return []


def _point_value(dp) -> float:
    if dp.HasField("as_int"):
        return float(dp.as_int)
    if dp.HasField("as_double"):
        return dp.as_double
    return 0.0


@app.post("/v1/metrics")
async def ingest_otlp_protobuf(request: Request):
    """Accept a real OpenTelemetry OTLP/HTTP protobuf metrics export."""
    if not OTLP_PROTOBUF_AVAILABLE:
        raise HTTPException(status_code=501, detail="OTLP protobuf support not installed")
    body = await request.body()
    if not body:
        raise HTTPException(status_code=400, detail="Empty body")
    try:
        req = ExportMetricsServiceRequest()
        req.ParseFromString(body)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid OTLP protobuf: {e}")

    grouped: dict[tuple, dict] = {}
    accepted = 0
    skipped = 0

    for rm in req.resource_metrics:
        res_attrs = _kv_to_dict(rm.resource.attributes)
        res_email = res_attrs.get("user.email") or res_attrs.get("enduser.id")
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                name = metric.name
                for dp in _data_points(metric):
                    accepted += 1
                    dp_attrs = _kv_to_dict(dp.attributes)
                    attrs = {**res_attrs, **dp_attrs}
                    email = attrs.get("user.email") or attrs.get("enduser.id") or res_email
                    if not email:
                        skipped += 1
                        continue
                    user = await db.users.find_one({"email": email})
                    if not user:
                        skipped += 1
                        continue

                    model = attrs.get("model") or "claude-sonnet-4-5"
                    session_id = attrs.get("session.id") or str(uuid.uuid4())
                    ts = now_iso()
                    key = (user["id"], session_id, model, ts[:13])
                    evt = grouped.setdefault(
                        key,
                        {
                            "id": str(uuid.uuid4()),
                            "user_id": user["id"],
                            "manager_id": user["manager_id"],
                            "group_id": user["group_id"],
                            "department_id": user["department_id"],
                            "model": model,
                            "input_tokens": 0,
                            "output_tokens": 0,
                            "cache_read_tokens": 0,
                            "cache_creation_tokens": 0,
                            "total_tokens": 0,
                            "cost_usd": 0.0,
                            "source": "OTEL",
                            "session_id": session_id,
                            "timestamp": ts,
                            "received_by": "otel-target:8002/protobuf",
                        },
                    )
                    v = int(_point_value(dp))
                    if name == "claude_code.token.usage":
                        t = (attrs.get("type") or "").lower()
                        if t == "input":
                            evt["input_tokens"] += v
                        elif t == "output":
                            evt["output_tokens"] += v
                        elif t in ("cacheread", "cache_read"):
                            evt["cache_read_tokens"] += v
                        elif t in ("cachecreation", "cache_creation"):
                            evt["cache_creation_tokens"] += v
                        else:
                            evt["input_tokens"] += v
                    elif name == "claude_code.cost.usage":
                        evt["cost_usd"] += float(_point_value(dp))

    docs = []
    for evt in grouped.values():
        evt["total_tokens"] = (
            evt["input_tokens"]
            + evt["output_tokens"]
            + evt["cache_read_tokens"]
            + evt["cache_creation_tokens"]
        )
        if evt["cost_usd"] <= 0 and evt["total_tokens"] > 0:
            evt["cost_usd"] = compute_cost(
                evt["model"],
                evt["input_tokens"],
                evt["output_tokens"],
                evt["cache_read_tokens"],
                evt["cache_creation_tokens"],
            )
        docs.append(evt)
    if docs:
        await db.usage_events.insert_many(docs)

    event_ids = [d["id"] for d in docs]
    await db.otel_raw.update_one(
        {"id": raw_id},
        {"$set": {"parsed_event_ids": event_ids, "summary": {"accepted": accepted, "skipped": skipped, "events_written": len(docs)}}},
    )

    return {
        "accepted_data_points": accepted,
        "skipped": skipped,
        "events_written": len(docs),
        "receiver": "otel-target:8002",
        "protocol": "otlp/http+protobuf",
        "raw_audit_id": raw_id,
    }
