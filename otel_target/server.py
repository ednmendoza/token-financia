"""Dedicated OTEL ingest target.

Runs as its own FastAPI app on port 8002 (supervised separately). The main
API server reaches it via an internal proxy at `/api/otel-receiver/*` so the
external URL stays unified, but the two processes can be deployed independently.

This service speaks an OTLP-ish JSON envelope that maps Claude Code's
`claude_code.token.usage` + `claude_code.cost.usage` metrics into MongoDB.
"""

from __future__ import annotations

import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field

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
        "expected_metrics": ["claude_code.token.usage", "claude_code.cost.usage"],
    }


@app.get("/healthz")
async def health():
    try:
        await db.command("ping")
        return {"status": "ok", "mongo": "up"}
    except Exception as e:  # pragma: no cover
        raise HTTPException(status_code=503, detail=f"mongo down: {e}")


@app.post("/v1/ingest")
async def ingest(batch: OtelBatch):
    """Accept a batch of Claude Code OTLP-style metrics and write events."""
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

    return {
        "accepted_metrics": accepted,
        "skipped": skipped,
        "events_written": len(docs),
        "receiver": "otel-target:8002",
    }


@app.on_event("shutdown")
async def on_shutdown():
    client.close()
