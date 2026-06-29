"""AI Token Monitoring API.

Tracks Claude / Anthropic token usage across organisational hierarchy
(department -> group -> manager -> user) with both a direct REST ingestion
endpoint and an OTEL-style ingestion endpoint that understands Claude Code's
`claude_code.token.usage` / `claude_code.cost.usage` metrics.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, Field
from starlette.middleware.cors import CORSMiddleware

from anthropic_admin import (
    AnthropicAdminClient,
    AnthropicAdminError,
    collect_cost,
    collect_usage,
    mask_key,
)
from integrations import build_grip_router, build_rippling_router
from pricing import PRICING, compute_cost, model_family
from seed_data import ensure_seed

ROOT_DIR = Path(__file__).parent
load_dotenv(ROOT_DIR / ".env")

mongo_url = os.environ["MONGO_URL"]
client = AsyncIOMotorClient(mongo_url)
db = client[os.environ["DB_NAME"]]

app = FastAPI(title="AI Token Monitor")
api = APIRouter(prefix="/api")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s :: %(message)s")
logger = logging.getLogger("token-monitor")


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------
class UsageIngest(BaseModel):
    user_email: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    session_id: str | None = None
    timestamp: str | None = None  # ISO 8601


class OtelMetric(BaseModel):
    """Simplified OTLP-style metric payload Claude Code can emit via collector."""

    metric_name: str  # claude_code.token.usage | claude_code.cost.usage
    value: float
    attributes: dict[str, Any] = Field(default_factory=dict)
    timestamp: str | None = None


class OtelBatch(BaseModel):
    resource_attributes: dict[str, Any] = Field(default_factory=dict)
    metrics: list[OtelMetric]


class BudgetRequestCreate(BaseModel):
    group_id: str
    manager_id: str
    requested_limit: float
    reason: str
    justification: str | None = None


class BudgetDecision(BaseModel):
    decision: str  # "approved" | "rejected"
    note: str | None = None
    decided_by: str | None = None


class BudgetUpdate(BaseModel):
    limit_usd: float


class AdminKeyPayload(BaseModel):
    admin_key: str


class SyncRequest(BaseModel):
    start_date: str  # YYYY-MM-DD
    end_date: str    # YYYY-MM-DD


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _strip_id(d: dict) -> dict:
    d.pop("_id", None)
    return d


async def _resolve_user(email: str) -> dict | None:
    return await db.users.find_one({"email": email})


async def _record_event(event: dict) -> None:
    await db.usage_events.insert_one(event)


# ---------------------------------------------------------------------------
# Health / meta
# ---------------------------------------------------------------------------
@api.get("/")
async def root():
    return {"service": "ai-token-monitor", "status": "ok"}


@api.get("/pricing")
async def get_pricing():
    return PRICING


# ---------------------------------------------------------------------------
# Org hierarchy
# ---------------------------------------------------------------------------
@api.get("/org/departments")
async def list_departments():
    docs = await db.departments.find({}, {"_id": 0}).to_list(500)
    return docs


@api.get("/org/groups")
async def list_groups(department_id: str | None = None):
    q = {"department_id": department_id} if department_id else {}
    return await db.groups.find(q, {"_id": 0}).to_list(500)


@api.get("/org/managers")
async def list_managers():
    return await db.managers.find({}, {"_id": 0}).to_list(500)


@api.get("/org/users")
async def list_users():
    return await db.users.find({}, {"_id": 0}).to_list(2000)


# ---------------------------------------------------------------------------
# Ingestion: direct API
# ---------------------------------------------------------------------------
@api.post("/ingest/usage")
async def ingest_usage(payload: UsageIngest):
    user = await _resolve_user(payload.user_email)
    if not user:
        raise HTTPException(status_code=404, detail=f"Unknown user: {payload.user_email}")

    cost = compute_cost(
        payload.model,
        payload.input_tokens,
        payload.output_tokens,
        payload.cache_read_tokens,
        payload.cache_creation_tokens,
    )
    ts = payload.timestamp or now_iso()
    event = {
        "id": str(uuid.uuid4()),
        "user_id": user["id"],
        "manager_id": user["manager_id"],
        "group_id": user["group_id"],
        "department_id": user["department_id"],
        "model": payload.model,
        "input_tokens": payload.input_tokens,
        "output_tokens": payload.output_tokens,
        "cache_read_tokens": payload.cache_read_tokens,
        "cache_creation_tokens": payload.cache_creation_tokens,
        "total_tokens": (
            payload.input_tokens
            + payload.output_tokens
            + payload.cache_read_tokens
            + payload.cache_creation_tokens
        ),
        "cost_usd": cost,
        "source": "API",
        "session_id": payload.session_id or str(uuid.uuid4()),
        "timestamp": ts,
    }
    await _record_event(event)
    return {"accepted": 1, "cost_usd": cost, "event_id": event["id"]}


# ---------------------------------------------------------------------------
# Ingestion: OTEL receiver (proxy to dedicated otel_target server on :8002)
# ---------------------------------------------------------------------------
import httpx as _httpx

OTEL_TARGET_INTERNAL = os.environ.get("OTEL_TARGET_INTERNAL", "http://127.0.0.1:8002")


@api.api_route(
    "/otel-receiver/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
)
async def otel_proxy(path: str, request: Request):
    """Forward any /api/otel-receiver/* request to the dedicated OTEL target."""
    url = f"{OTEL_TARGET_INTERNAL}/{path}"
    body = await request.body()
    headers = {
        k: v
        for k, v in request.headers.items()
        if k.lower() not in ("host", "content-length", "connection")
    }
    try:
        async with _httpx.AsyncClient(timeout=30.0) as forwarder:
            r = await forwarder.request(
                request.method,
                url,
                content=body,
                headers=headers,
                params=request.query_params,
            )
    except _httpx.RequestError as e:
        raise HTTPException(status_code=502, detail=f"OTEL target unreachable: {e}")
    content_type = r.headers.get("content-type", "application/json")
    return Response(content=r.content, status_code=r.status_code, media_type=content_type)


@api.post("/ingest/otel")
async def ingest_otel_legacy(request: Request):
    """Backwards-compatible alias that forwards to the dedicated OTEL target."""
    body = await request.body()
    url = f"{OTEL_TARGET_INTERNAL}/v1/ingest"
    try:
        async with _httpx.AsyncClient(timeout=30.0) as forwarder:
            r = await forwarder.post(url, content=body, headers={"content-type": "application/json"})
    except _httpx.RequestError as e:
        raise HTTPException(status_code=502, detail=f"OTEL target unreachable: {e}")
    return Response(content=r.content, status_code=r.status_code, media_type="application/json")


# ---------------------------------------------------------------------------
# Recent ingestion events
# ---------------------------------------------------------------------------
@api.get("/events/recent")
async def recent_events(limit: int = 50, source: str | None = None):
    q: dict[str, Any] = {}
    if source in ("API", "OTEL"):
        q["source"] = source
    docs = (
        await db.usage_events.find(q, {"_id": 0})
        .sort("timestamp", -1)
        .to_list(min(max(1, limit), 200))
    )
    # enrich with user / department / group names
    user_ids = list({d["user_id"] for d in docs})
    dept_ids = list({d["department_id"] for d in docs})
    grp_ids = list({d["group_id"] for d in docs})
    users = {
        u["id"]: u
        for u in await db.users.find({"id": {"$in": user_ids}}, {"_id": 0}).to_list(2000)
    }
    depts = {
        d["id"]: d["name"]
        for d in await db.departments.find({"id": {"$in": dept_ids}}, {"_id": 0}).to_list(500)
    }
    grps = {
        g["id"]: g["name"]
        for g in await db.groups.find({"id": {"$in": grp_ids}}, {"_id": 0}).to_list(500)
    }
    for d in docs:
        u = users.get(d["user_id"], {})
        d["user_name"] = u.get("name")
        d["user_email"] = u.get("email")
        d["department_name"] = depts.get(d["department_id"])
        d["group_name"] = grps.get(d["group_id"])
    return docs


# ---------------------------------------------------------------------------
# Dashboard aggregations
# ---------------------------------------------------------------------------
def _date_range(days: int) -> tuple[str, str]:
    end = datetime.now(timezone.utc)
    start = (end - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    return start.isoformat(), end.isoformat()


@api.get("/dashboard/summary")
async def dashboard_summary(days: int = 1):
    """KPIs for the given lookback window (default today)."""
    start_iso, end_iso = _date_range(days)
    pipeline = [
        {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
        {
            "$group": {
                "_id": None,
                "total_tokens": {"$sum": "$total_tokens"},
                "input_tokens": {"$sum": "$input_tokens"},
                "output_tokens": {"$sum": "$output_tokens"},
                "cost_usd": {"$sum": "$cost_usd"},
                "users": {"$addToSet": "$user_id"},
                "events": {"$sum": 1},
            }
        },
    ]
    res = await db.usage_events.aggregate(pipeline).to_list(1)
    base = res[0] if res else {
        "total_tokens": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost_usd": 0,
        "users": [],
        "events": 0,
    }

    # Top model (by tokens)
    top_model_doc = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {"$group": {"_id": "$model", "tokens": {"$sum": "$total_tokens"}}},
            {"$sort": {"tokens": -1}},
            {"$limit": 1},
        ]
    ).to_list(1)
    top_model = top_model_doc[0]["_id"] if top_model_doc else None

    return {
        "window_days": days,
        "total_tokens": int(base.get("total_tokens", 0) or 0),
        "input_tokens": int(base.get("input_tokens", 0) or 0),
        "output_tokens": int(base.get("output_tokens", 0) or 0),
        "cost_usd": round(float(base.get("cost_usd", 0) or 0), 2),
        "active_users": len(base.get("users", []) or []),
        "events": int(base.get("events", 0) or 0),
        "top_model": top_model,
        "top_model_family": model_family(top_model) if top_model else None,
    }


@api.get("/dashboard/timeseries")
async def dashboard_timeseries(days: int = 14):
    start_iso, end_iso = _date_range(days)
    pipeline = [
        {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
        {
            "$group": {
                "_id": {"day": {"$substr": ["$timestamp", 0, 10]}, "model": "$model"},
                "tokens": {"$sum": "$total_tokens"},
                "cost": {"$sum": "$cost_usd"},
            }
        },
        {"$sort": {"_id.day": 1}},
    ]
    rows = await db.usage_events.aggregate(pipeline).to_list(2000)

    by_day: dict[str, dict] = {}
    for r in rows:
        day = r["_id"]["day"]
        model = r["_id"]["model"]
        fam = model_family(model)
        bucket = by_day.setdefault(
            day,
            {"day": day, "tokens": 0, "cost": 0.0, "Sonnet": 0, "Opus": 0, "Haiku": 0},
        )
        bucket["tokens"] += int(r["tokens"])
        bucket["cost"] += float(r["cost"])
        bucket[fam] += int(r["tokens"])

    # Fill missing days with zeros
    series = []
    today = datetime.now(timezone.utc).date()
    for i in range(days, -1, -1):
        d = (today - timedelta(days=i)).isoformat()
        if d in by_day:
            entry = by_day[d]
            entry["cost"] = round(entry["cost"], 2)
            series.append(entry)
        else:
            series.append(
                {"day": d, "tokens": 0, "cost": 0.0, "Sonnet": 0, "Opus": 0, "Haiku": 0}
            )
    return series


@api.get("/dashboard/breakdown")
async def dashboard_breakdown(
    dimension: str = Query("department", pattern="^(department|group|manager|user)$"),
    days: int = 7,
):
    start_iso, end_iso = _date_range(days)
    field_map = {
        "department": "department_id",
        "group": "group_id",
        "manager": "manager_id",
        "user": "user_id",
    }
    group_field = field_map[dimension]

    pipeline = [
        {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
        {
            "$group": {
                "_id": f"${group_field}",
                "tokens": {"$sum": "$total_tokens"},
                "input_tokens": {"$sum": "$input_tokens"},
                "output_tokens": {"$sum": "$output_tokens"},
                "cost": {"$sum": "$cost_usd"},
                "events": {"$sum": 1},
                "users": {"$addToSet": "$user_id"},
                "api_tokens": {"$sum": {"$cond": [{"$eq": ["$source", "API"]}, "$total_tokens", 0]}},
                "otel_tokens": {"$sum": {"$cond": [{"$eq": ["$source", "OTEL"]}, "$total_tokens", 0]}},
                "api_events": {"$sum": {"$cond": [{"$eq": ["$source", "API"]}, 1, 0]}},
                "otel_events": {"$sum": {"$cond": [{"$eq": ["$source", "OTEL"]}, 1, 0]}},
            }
        },
        {"$sort": {"tokens": -1}},
    ]
    rows = await db.usage_events.aggregate(pipeline).to_list(2000)

    # name lookup
    coll_map = {
        "department": db.departments,
        "group": db.groups,
        "manager": db.managers,
        "user": db.users,
    }
    ids = [r["_id"] for r in rows if r["_id"]]
    names = {
        d["id"]: d
        for d in await coll_map[dimension].find({"id": {"$in": ids}}, {"_id": 0}).to_list(5000)
    }

    out = []
    for r in rows:
        meta = names.get(r["_id"], {})
        out.append(
            {
                "id": r["_id"],
                "name": meta.get("name", "Unassigned"),
                "email": meta.get("email"),
                "tokens": int(r["tokens"]),
                "input_tokens": int(r["input_tokens"]),
                "output_tokens": int(r["output_tokens"]),
                "cost_usd": round(float(r["cost"]), 2),
                "events": int(r["events"]),
                "user_count": len(r.get("users", [])),
                "api_tokens": int(r.get("api_tokens", 0)),
                "otel_tokens": int(r.get("otel_tokens", 0)),
                "api_events": int(r.get("api_events", 0)),
                "otel_events": int(r.get("otel_events", 0)),
            }
        )
    return out


@api.get("/dashboard/model-mix")
async def dashboard_model_mix(days: int = 7):
    start_iso, end_iso = _date_range(days)
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {
                "$group": {
                    "_id": "$model",
                    "tokens": {"$sum": "$total_tokens"},
                    "cost": {"$sum": "$cost_usd"},
                }
            },
            {"$sort": {"tokens": -1}},
        ]
    ).to_list(20)
    return [
        {
            "model": r["_id"],
            "family": model_family(r["_id"]),
            "tokens": int(r["tokens"]),
            "cost_usd": round(float(r["cost"]), 2),
        }
        for r in rows
    ]


@api.get("/dashboard/source-mix")
async def dashboard_source_mix(days: int = 7):
    start_iso, end_iso = _date_range(days)
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {"$group": {"_id": "$source", "events": {"$sum": 1}, "tokens": {"$sum": "$total_tokens"}}},
        ]
    ).to_list(10)
    return [
        {"source": r["_id"], "events": int(r["events"]), "tokens": int(r["tokens"])} for r in rows
    ]


# ---------------------------------------------------------------------------
# Budgets
# ---------------------------------------------------------------------------
def _month_window() -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return start.isoformat(), now.isoformat()


async def _spend_by_group_this_month() -> dict[str, float]:
    start_iso, end_iso = _month_window()
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {"$group": {"_id": "$group_id", "spent": {"$sum": "$cost_usd"}}},
        ]
    ).to_list(500)
    return {r["_id"]: float(r["spent"]) for r in rows}


@api.get("/budgets")
async def list_budgets():
    """Return every group budget with month-to-date spend & status."""
    budgets = await db.budgets.find({}, {"_id": 0}).to_list(500)
    spend = await _spend_by_group_this_month()
    depts = {
        d["id"]: d["name"]
        for d in await db.departments.find({}, {"_id": 0}).to_list(500)
    }
    mgrs = {
        m["group_id"]: m
        for m in await db.managers.find({}, {"_id": 0}).to_list(500)
    }
    out = []
    for b in budgets:
        spent = round(spend.get(b["scope_id"], 0.0), 2)
        limit = float(b["limit_usd"])
        pct = (spent / limit * 100.0) if limit > 0 else 0.0
        if pct >= 100:
            status = "over"
        elif pct >= 80:
            status = "warning"
        else:
            status = "healthy"
        mgr = mgrs.get(b["scope_id"], {})
        out.append(
            {
                **b,
                "department_name": depts.get(b.get("department_id")),
                "manager_id": mgr.get("id"),
                "manager_name": mgr.get("name"),
                "manager_email": mgr.get("email"),
                "spent_usd": spent,
                "remaining_usd": round(max(0.0, limit - spent), 2),
                "pct_used": round(pct, 2),
                "status": status,
            }
        )
    out.sort(key=lambda r: r["pct_used"], reverse=True)
    return out


@api.patch("/budgets/{budget_id}")
async def update_budget(budget_id: str, payload: BudgetUpdate):
    res = await db.budgets.update_one(
        {"id": budget_id},
        {
            "$set": {
                "limit_usd": float(payload.limit_usd),
                "updated_at": now_iso(),
                "source": "manual",
            }
        },
    )
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="Budget not found")
    return {"updated": True}


# ---------------------------------------------------------------------------
# Hierarchical budgets (department / manager / user) + Anthropic-sourced derive
# ---------------------------------------------------------------------------
async def _spend_by_scope(field: str) -> dict[str, float]:
    start_iso, end_iso = _month_window()
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {"$group": {"_id": f"${field}", "spent": {"$sum": "$cost_usd"}}},
        ]
    ).to_list(2000)
    return {r["_id"]: float(r["spent"]) for r in rows}


async def _historical_avg_cost(field: str, days: int = 30) -> dict[str, float]:
    end = datetime.now(timezone.utc)
    start = (end - timedelta(days=days)).isoformat()
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": start}}},
            {"$group": {"_id": f"${field}", "spent": {"$sum": "$cost_usd"}}},
        ]
    ).to_list(2000)
    # Normalise to monthly equivalent and add 20% headroom
    factor = (30 / max(1, days)) * 1.2
    return {r["_id"]: round(float(r["spent"]) * factor, 2) for r in rows}


@api.post("/budgets/derive")
async def derive_budgets():
    """Derive department / manager / user budgets.

    - Department total = sum of its group budgets.
    - Manager budget = sum of group budgets where group.manager_id == manager.id.
    - User budget = group_budget / number_of_users_in_group.
    - If Anthropic Admin is connected and a workspace cap was synced, we mark the
      group's source as 'anthropic_workspace'; otherwise 'auto_history' is used.
    """
    now = now_iso()
    # Refresh group budgets from history if their source is auto/missing
    group_budgets = await db.budgets.find({"scope_type": "group"}, {"_id": 0}).to_list(500)
    avg_by_group = await _historical_avg_cost("group_id", days=30)
    refreshed = 0
    for b in group_budgets:
        if b.get("source") in (None, "auto_history"):
            new_limit = avg_by_group.get(b["scope_id"], b["limit_usd"])
            if new_limit > 0 and abs(new_limit - b["limit_usd"]) / max(1.0, b["limit_usd"]) > 0.05:
                await db.budgets.update_one(
                    {"id": b["id"]},
                    {"$set": {"limit_usd": new_limit, "updated_at": now, "source": "auto_history"}},
                )
                refreshed += 1

    groups = await db.groups.find({}, {"_id": 0}).to_list(500)
    refreshed_group_budgets = {b["scope_id"]: b for b in await db.budgets.find({"scope_type": "group"}, {"_id": 0}).to_list(500)}

    # Department budgets = sum of group budgets in dept
    dept_totals: dict[str, float] = {}
    for g in groups:
        gb = refreshed_group_budgets.get(g["id"])
        if gb:
            dept_totals[g["department_id"]] = dept_totals.get(g["department_id"], 0.0) + float(gb["limit_usd"])
    departments = await db.departments.find({}, {"_id": 0}).to_list(500)
    dept_count = 0
    for d in departments:
        await db.budgets.update_one(
            {"scope_type": "department", "scope_id": d["id"]},
            {
                "$set": {
                    "limit_usd": round(dept_totals.get(d["id"], 0.0), 2),
                    "scope_name": d["name"],
                    "department_id": d["id"],
                    "period": "monthly",
                    "source": "rolled_up",
                    "updated_at": now,
                },
                "$setOnInsert": {"id": str(uuid.uuid4()), "scope_type": "department", "currency": "USD", "created_at": now},
            },
            upsert=True,
        )
        dept_count += 1

    # Manager budgets = group budget where group.manager_id matches
    mgr_totals: dict[str, float] = {}
    for g in groups:
        mgr_id = g.get("manager_id")
        gb = refreshed_group_budgets.get(g["id"])
        if mgr_id and gb:
            mgr_totals[mgr_id] = mgr_totals.get(mgr_id, 0.0) + float(gb["limit_usd"])
    managers = await db.managers.find({}, {"_id": 0}).to_list(500)
    mgr_count = 0
    for m in managers:
        await db.budgets.update_one(
            {"scope_type": "manager", "scope_id": m["id"]},
            {
                "$set": {
                    "limit_usd": round(mgr_totals.get(m["id"], 0.0), 2),
                    "scope_name": m["name"],
                    "department_id": m.get("department_id"),
                    "period": "monthly",
                    "source": "rolled_up",
                    "updated_at": now,
                },
                "$setOnInsert": {"id": str(uuid.uuid4()), "scope_type": "manager", "currency": "USD", "created_at": now},
            },
            upsert=True,
        )
        mgr_count += 1

    # User budgets = group budget / user count in group
    user_count_per_group: dict[str, int] = {}
    all_users = await db.users.find({}, {"_id": 0}).to_list(5000)
    for u in all_users:
        gid = u.get("group_id")
        if gid:
            user_count_per_group[gid] = user_count_per_group.get(gid, 0) + 1
    user_count = 0
    for u in all_users:
        gid = u.get("group_id")
        gb = refreshed_group_budgets.get(gid)
        if gb and user_count_per_group.get(gid):
            per_user = round(float(gb["limit_usd"]) / user_count_per_group[gid], 2)
            await db.budgets.update_one(
                {"scope_type": "user", "scope_id": u["id"]},
                {
                    "$set": {
                        "limit_usd": per_user,
                        "scope_name": u["name"],
                        "department_id": u.get("department_id"),
                        "period": "monthly",
                        "source": "rolled_up",
                        "updated_at": now,
                    },
                    "$setOnInsert": {"id": str(uuid.uuid4()), "scope_type": "user", "currency": "USD", "created_at": now},
                },
                upsert=True,
            )
            user_count += 1

    # If Anthropic key is configured, tag groups whose workspace appears in pulled buckets
    anth_doc = await db.admin_keys.find_one({"_id": "anthropic"})
    workspaces_seen = 0
    if anth_doc:
        ws_ids = await db.anthropic_buckets.distinct("workspace_id")
        workspaces_seen = len([w for w in ws_ids if w])
        if ws_ids:
            await db.budgets.update_many(
                {"scope_type": "group", "source": "auto_history"},
                {"$set": {"anthropic_workspace_hint": "matched_to_workspace", "source": "anthropic_workspace"}},
            )

    return {
        "groups_refreshed": refreshed,
        "departments_upserted": dept_count,
        "managers_upserted": mgr_count,
        "users_upserted": user_count,
        "anthropic_workspaces_seen": workspaces_seen,
    }




# ---------------------------------------------------------------------------
# Budget requests
# ---------------------------------------------------------------------------
@api.post("/budget-requests")
async def create_budget_request(payload: BudgetRequestCreate):
    budget = await db.budgets.find_one({"scope_id": payload.group_id})
    if not budget:
        raise HTTPException(status_code=404, detail="Group has no budget")
    manager = await db.managers.find_one({"id": payload.manager_id})
    if not manager:
        raise HTTPException(status_code=404, detail="Unknown manager")
    if payload.requested_limit <= budget["limit_usd"]:
        raise HTTPException(
            status_code=400,
            detail=f"Requested limit must be greater than current ({budget['limit_usd']:.2f})",
        )

    group = await db.groups.find_one({"id": payload.group_id}, {"_id": 0})
    req = {
        "id": str(uuid.uuid4()),
        "group_id": payload.group_id,
        "group_name": group["name"] if group else None,
        "department_id": budget.get("department_id"),
        "manager_id": payload.manager_id,
        "manager_name": manager["name"],
        "manager_email": manager["email"],
        "current_limit": float(budget["limit_usd"]),
        "requested_limit": float(payload.requested_limit),
        "delta_usd": round(float(payload.requested_limit) - float(budget["limit_usd"]), 2),
        "reason": payload.reason,
        "justification": payload.justification,
        "status": "pending",
        "decision_note": None,
        "decided_by": None,
        "created_at": now_iso(),
        "decided_at": None,
    }
    await db.budget_requests.insert_one(req)
    req.pop("_id", None)
    # fire-and-forget notification (best effort)
    try:
        await _send_notifications(
            title=f"Budget increase requested · {req['group_name']}",
            text=f"{req['manager_name']} requested ${req['requested_limit']:.0f}/mo for {req['group_name']} (current ${req['current_limit']:.0f}).",
            request=req,
        )
    except Exception:
        pass
    return req


@api.get("/budget-requests")
async def list_budget_requests(status: str | None = None, limit: int = 100):
    q: dict = {}
    if status in ("pending", "approved", "rejected"):
        q["status"] = status
    docs = (
        await db.budget_requests.find(q, {"_id": 0})
        .sort("created_at", -1)
        .to_list(min(max(1, limit), 500))
    )
    return docs


@api.post("/budget-requests/{request_id}/decision")
async def decide_budget_request(request_id: str, payload: BudgetDecision):
    decision = payload.decision.lower()
    if decision not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="decision must be approved|rejected")

    req = await db.budget_requests.find_one({"id": request_id})
    if not req:
        raise HTTPException(status_code=404, detail="Request not found")
    if req["status"] != "pending":
        raise HTTPException(status_code=400, detail="Request already decided")

    decided_at = now_iso()
    update = {
        "status": decision,
        "decision_note": payload.note,
        "decided_by": payload.decided_by or "admin",
        "decided_at": decided_at,
    }
    await db.budget_requests.update_one({"id": request_id}, {"$set": update})

    if decision == "approved":
        await db.budgets.update_one(
            {"scope_id": req["group_id"]},
            {
                "$set": {
                    "limit_usd": float(req["requested_limit"]),
                    "updated_at": decided_at,
                }
            },
        )
    out = {**req, **update}
    out.pop("_id", None)
    try:
        verb = "approved" if decision == "approved" else "rejected"
        await _send_notifications(
            title=f"Budget request {verb} · {req.get('group_name')}",
            text=f"Decision: {verb}. Reminder: if approved, raise the matching workspace spend limit in the Anthropic Console.",
            request=out,
        )
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# Realtime
# ---------------------------------------------------------------------------
@api.get("/realtime/live")
async def realtime_live(minutes: int = 10):
    """Snapshot of activity in the last N minutes — used by Dashboard live strip."""
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": since}}},
            {
                "$group": {
                    "_id": None,
                    "tokens": {"$sum": "$total_tokens"},
                    "cost": {"$sum": "$cost_usd"},
                    "events": {"$sum": 1},
                    "users": {"$addToSet": "$user_id"},
                    "otel_events": {
                        "$sum": {"$cond": [{"$eq": ["$source", "OTEL"]}, 1, 0]}
                    },
                }
            },
        ]
    ).to_list(1)

    base = rows[0] if rows else {
        "tokens": 0, "cost": 0, "events": 0, "users": [], "otel_events": 0,
    }

    # Top spender in the window
    top_rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": since}}},
            {"$group": {"_id": "$user_id", "spent": {"$sum": "$cost_usd"}, "tokens": {"$sum": "$total_tokens"}}},
            {"$sort": {"spent": -1}},
            {"$limit": 1},
        ]
    ).to_list(1)
    top_user = None
    if top_rows:
        u = await db.users.find_one({"id": top_rows[0]["_id"]}, {"_id": 0})
        if u:
            top_user = {
                "id": u["id"],
                "name": u["name"],
                "email": u["email"],
                "spent_usd": round(float(top_rows[0]["spent"]), 2),
                "tokens": int(top_rows[0]["tokens"]),
            }

    return {
        "window_minutes": minutes,
        "tokens": int(base.get("tokens", 0) or 0),
        "cost_usd": round(float(base.get("cost", 0) or 0), 2),
        "events": int(base.get("events", 0) or 0),
        "otel_events": int(base.get("otel_events", 0) or 0),
        "active_users": len(base.get("users", []) or []),
        "top_user": top_user,
        "as_of": now_iso(),
    }


@api.get("/realtime/live-users")
async def realtime_live_users(minutes: int = 10, limit: int = 8):
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
    rows = await db.usage_events.aggregate(
        [
            {"$match": {"timestamp": {"$gte": since}}},
            {
                "$group": {
                    "_id": "$user_id",
                    "tokens": {"$sum": "$total_tokens"},
                    "spent": {"$sum": "$cost_usd"},
                    "events": {"$sum": 1},
                    "last_seen": {"$max": "$timestamp"},
                    "last_model": {"$last": "$model"},
                }
            },
            {"$sort": {"spent": -1}},
            {"$limit": max(1, min(limit, 50))},
        ]
    ).to_list(50)
    ids = [r["_id"] for r in rows]
    users = {
        u["id"]: u
        for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0}).to_list(500)
    }
    return [
        {
            "user_id": r["_id"],
            "name": users.get(r["_id"], {}).get("name"),
            "email": users.get(r["_id"], {}).get("email"),
            "tokens": int(r["tokens"]),
            "spent_usd": round(float(r["spent"]), 2),
            "events": int(r["events"]),
            "last_seen": r["last_seen"],
            "last_model": r.get("last_model"),
        }
        for r in rows
    ]


@api.get("/realtime/feed")
async def realtime_feed(limit: int = 12):
    docs = (
        await db.usage_events.find({}, {"_id": 0})
        .sort("timestamp", -1)
        .to_list(min(max(1, limit), 50))
    )
    ids = list({d["user_id"] for d in docs})
    grps = list({d["group_id"] for d in docs})
    users = {
        u["id"]: u
        for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0}).to_list(500)
    }
    gnames = {
        g["id"]: g["name"]
        for g in await db.groups.find({"id": {"$in": grps}}, {"_id": 0}).to_list(500)
    }
    for d in docs:
        u = users.get(d["user_id"], {})
        d["user_name"] = u.get("name")
        d["user_email"] = u.get("email")
        d["group_name"] = gnames.get(d["group_id"])
    return docs


# ---------------------------------------------------------------------------
# Live OTEL simulator (demo only) — emits 1-3 events every few seconds.
# ---------------------------------------------------------------------------
_simulator_state = {"task": None, "enabled": False}


async def _simulator_loop():
    """Generate small synthetic OTEL events for the live dashboard."""
    logger.info("OTEL live simulator started")
    try:
        while _simulator_state["enabled"]:
            try:
                users = await db.users.find({}, {"_id": 0}).to_list(500)
                if not users:
                    await asyncio.sleep(5)
                    continue
                burst = random.randint(1, 3)
                docs = []
                for _ in range(burst):
                    u = random.choice(users)
                    model = random.choices(
                        ["claude-sonnet-4-5", "claude-haiku-4-5", "claude-opus-4-5"],
                        weights=[6, 3, 1],
                    )[0]
                    inp = random.randint(800, 8500)
                    out = int(inp * random.uniform(0.2, 0.5))
                    cache_r = int(inp * random.uniform(0, 0.3))
                    cost = compute_cost(model, inp, out, cache_r, 0)
                    docs.append(
                        {
                            "id": str(uuid.uuid4()),
                            "user_id": u["id"],
                            "manager_id": u["manager_id"],
                            "group_id": u["group_id"],
                            "department_id": u["department_id"],
                            "model": model,
                            "input_tokens": inp,
                            "output_tokens": out,
                            "cache_read_tokens": cache_r,
                            "cache_creation_tokens": 0,
                            "total_tokens": inp + out + cache_r,
                            "cost_usd": cost,
                            "source": "OTEL",
                            "session_id": str(uuid.uuid4()),
                            "timestamp": now_iso(),
                            "simulated": True,
                        }
                    )
                if docs:
                    await db.usage_events.insert_many(docs)
            except Exception as e:  # pragma: no cover
                logger.warning("simulator tick failed: %s", e)
            await asyncio.sleep(random.uniform(5, 9))
    finally:
        logger.info("OTEL live simulator stopped")


@api.get("/realtime/simulator")
async def simulator_status():
    return {"enabled": _simulator_state["enabled"]}


@api.post("/realtime/simulator")
async def simulator_toggle(enabled: bool = Query(...)):
    if enabled and not _simulator_state["enabled"]:
        _simulator_state["enabled"] = True
        _simulator_state["task"] = asyncio.create_task(_simulator_loop())
    elif not enabled and _simulator_state["enabled"]:
        _simulator_state["enabled"] = False
        if _simulator_state["task"]:
            _simulator_state["task"].cancel()
            _simulator_state["task"] = None
    return {"enabled": _simulator_state["enabled"]}


# ---------------------------------------------------------------------------
# Anthropic Admin API integration (enterprise pull)
# ---------------------------------------------------------------------------
def _to_iso_day(s: str, end: bool = False) -> str:
    """Accept YYYY-MM-DD or full ISO; return RFC3339 UTC midnight (or 23:59:59)."""
    if "T" in s:
        return s
    base = datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if end:
        base = base.replace(hour=23, minute=59, second=59)
    return base.isoformat().replace("+00:00", "Z")


async def _load_admin_key() -> str | None:
    doc = await db.admin_keys.find_one({"_id": "anthropic"})
    return doc.get("key") if doc else None


@api.get("/anthropic/key/status")
async def anthropic_key_status():
    doc = await db.admin_keys.find_one({"_id": "anthropic"})
    if not doc:
        return {"configured": False}
    return {
        "configured": True,
        "masked": mask_key(doc.get("key", "")),
        "organization": doc.get("organization"),
        "saved_at": doc.get("saved_at"),
        "last_validated_at": doc.get("last_validated_at"),
    }


@api.post("/anthropic/key")
async def anthropic_save_key(payload: AdminKeyPayload):
    key = (payload.admin_key or "").strip()
    if not key.startswith("sk-ant-admin"):
        raise HTTPException(
            status_code=400,
            detail="Admin API keys must start with 'sk-ant-admin'. Use a key from Claude Console → Admin keys.",
        )
    async with AnthropicAdminClient(key) as client:
        try:
            org = await client.whoami()
        except AnthropicAdminError as e:
            raise HTTPException(status_code=e.status_code or 502, detail=f"Key validation failed: {e.detail}")
    now = now_iso()
    await db.admin_keys.update_one(
        {"_id": "anthropic"},
        {
            "$set": {
                "key": key,
                "organization": org,
                "saved_at": now,
                "last_validated_at": now,
            }
        },
        upsert=True,
    )
    return {"configured": True, "organization": org, "masked": mask_key(key)}


@api.delete("/anthropic/key")
async def anthropic_clear_key():
    await db.admin_keys.delete_one({"_id": "anthropic"})
    return {"configured": False}


@api.post("/anthropic/key/test")
async def anthropic_test_key():
    key = await _load_admin_key()
    if not key:
        raise HTTPException(status_code=400, detail="No Admin key configured")
    async with AnthropicAdminClient(key) as client:
        try:
            org = await client.whoami()
        except AnthropicAdminError as e:
            raise HTTPException(status_code=e.status_code or 502, detail=e.detail)
    await db.admin_keys.update_one(
        {"_id": "anthropic"}, {"$set": {"last_validated_at": now_iso(), "organization": org}}
    )
    return {"ok": True, "organization": org}


async def _run_sync(start: str, end: str, source: str) -> dict:
    """Perform a usage + cost pull, persist to anthropic_buckets / anthropic_costs."""
    key = await _load_admin_key()
    if not key:
        raise HTTPException(status_code=400, detail="No Admin key configured")
    s_iso = _to_iso_day(start)
    e_iso = _to_iso_day(end, end=True)

    started_at = now_iso()
    log = {
        "id": str(uuid.uuid4()),
        "started_at": started_at,
        "source": source,  # "manual" | "scheduled"
        "start_date": start,
        "end_date": end,
        "status": "running",
    }
    await db.anthropic_syncs.insert_one(log)

    try:
        async with AnthropicAdminClient(key) as client:
            usage_rows = await collect_usage(client, s_iso, e_iso)
            cost_rows = await collect_cost(client, s_iso, e_iso)
    except AnthropicAdminError as e:
        await db.anthropic_syncs.update_one(
            {"id": log["id"]},
            {"$set": {"status": "failed", "error": e.detail, "ended_at": now_iso()}},
        )
        raise HTTPException(status_code=e.status_code or 502, detail=e.detail)

    # Upsert buckets (idempotent on bucket_start + workspace + model)
    for r in usage_rows:
        await db.anthropic_buckets.update_one(
            {
                "bucket_start": r["bucket_start"],
                "workspace_id": r.get("workspace_id"),
                "model": r.get("model"),
            },
            {"$set": r},
            upsert=True,
        )
    for r in cost_rows:
        await db.anthropic_costs.update_one(
            {
                "bucket_start": r["bucket_start"],
                "workspace_id": r.get("workspace_id"),
                "description": r.get("description"),
                "model": r.get("model"),
            },
            {"$set": r},
            upsert=True,
        )

    total_cost = round(sum(float(r.get("amount_usd") or 0) for r in cost_rows), 2)
    total_tokens = sum(
        int(r.get("uncached_input_tokens") or 0)
        + int(r.get("output_tokens") or 0)
        + int(r.get("cache_read_input_tokens") or 0)
        + int(r.get("cache_creation_input_tokens") or 0)
        for r in usage_rows
    )
    summary = {
        "status": "ok",
        "ended_at": now_iso(),
        "usage_rows": len(usage_rows),
        "cost_rows": len(cost_rows),
        "total_tokens": total_tokens,
        "total_cost_usd": total_cost,
    }
    await db.anthropic_syncs.update_one({"id": log["id"]}, {"$set": summary})
    return {**summary, "id": log["id"], "start_date": start, "end_date": end}


@api.post("/anthropic/sync")
async def anthropic_sync(payload: SyncRequest):
    return await _run_sync(payload.start_date, payload.end_date, source="manual")


@api.get("/anthropic/syncs")
async def anthropic_sync_history(limit: int = 25):
    docs = (
        await db.anthropic_syncs.find({}, {"_id": 0})
        .sort("started_at", -1)
        .to_list(min(max(1, limit), 200))
    )
    return docs


@api.get("/anthropic/summary")
async def anthropic_summary(days: int = 30):
    """Aggregated stats over the pulled Anthropic Admin data."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")

    usage_rows = await db.anthropic_buckets.aggregate(
        [
            {"$match": {"bucket_start": {"$gte": since}}},
            {
                "$group": {
                    "_id": None,
                    "tokens": {
                        "$sum": {
                            "$add": [
                                {"$ifNull": ["$uncached_input_tokens", 0]},
                                {"$ifNull": ["$output_tokens", 0]},
                                {"$ifNull": ["$cache_read_input_tokens", 0]},
                                {"$ifNull": ["$cache_creation_input_tokens", 0]},
                            ]
                        }
                    },
                    "workspaces": {"$addToSet": "$workspace_id"},
                    "models": {"$addToSet": "$model"},
                    "rows": {"$sum": 1},
                }
            },
        ]
    ).to_list(1)

    cost_rows = await db.anthropic_costs.aggregate(
        [
            {"$match": {"bucket_start": {"$gte": since}}},
            {"$group": {"_id": None, "cost": {"$sum": "$amount_usd"}, "rows": {"$sum": 1}}},
        ]
    ).to_list(1)

    by_workspace = await db.anthropic_costs.aggregate(
        [
            {"$match": {"bucket_start": {"$gte": since}}},
            {"$group": {"_id": "$workspace_id", "cost": {"$sum": "$amount_usd"}}},
            {"$sort": {"cost": -1}},
            {"$limit": 10},
        ]
    ).to_list(10)

    by_model = await db.anthropic_buckets.aggregate(
        [
            {"$match": {"bucket_start": {"$gte": since}}},
            {
                "$group": {
                    "_id": "$model",
                    "tokens": {
                        "$sum": {
                            "$add": [
                                {"$ifNull": ["$uncached_input_tokens", 0]},
                                {"$ifNull": ["$output_tokens", 0]},
                            ]
                        }
                    },
                }
            },
            {"$sort": {"tokens": -1}},
            {"$limit": 10},
        ]
    ).to_list(10)

    last = await db.anthropic_syncs.find_one({"status": "ok"}, {"_id": 0}, sort=[("started_at", -1)])

    base_u = usage_rows[0] if usage_rows else {"tokens": 0, "workspaces": [], "models": [], "rows": 0}
    base_c = cost_rows[0] if cost_rows else {"cost": 0, "rows": 0}

    return {
        "window_days": days,
        "total_tokens": int(base_u.get("tokens", 0) or 0),
        "total_cost_usd": round(float(base_c.get("cost", 0) or 0), 2),
        "workspaces": [w for w in base_u.get("workspaces", []) if w],
        "models": [m for m in base_u.get("models", []) if m],
        "usage_row_count": int(base_u.get("rows", 0) or 0),
        "cost_row_count": int(base_c.get("rows", 0) or 0),
        "by_workspace": [{"workspace_id": r["_id"], "cost_usd": round(float(r["cost"]), 2)} for r in by_workspace],
        "by_model": [{"model": r["_id"], "tokens": int(r["tokens"])} for r in by_model],
        "last_sync": last,
    }


# ---------------------------------------------------------------------------
# Daily scheduler (02:00 UTC)
# ---------------------------------------------------------------------------
_scheduler_state = {"task": None}


async def _daily_scheduler():
    while True:
        try:
            now = datetime.now(timezone.utc)
            target = now.replace(hour=2, minute=0, second=0, microsecond=0)
            if target <= now:
                target += timedelta(days=1)
            await asyncio.sleep((target - now).total_seconds())
            key = await _load_admin_key()
            if not key:
                logger.info("Daily Anthropic sync skipped: no admin key configured")
                continue
            yday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
            logger.info("Running scheduled Anthropic sync for %s", yday)
            try:
                await _run_sync(yday, yday, source="scheduled")
            except Exception as e:  # noqa
                logger.exception("Scheduled Anthropic sync failed: %s", e)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa
            logger.exception("Scheduler loop error: %s", e)
            await asyncio.sleep(60)


# ---------------------------------------------------------------------------
# CSV / JSON exports
# ---------------------------------------------------------------------------
def _csv_response(rows: list[dict], filename: str) -> StreamingResponse:
    buf = io.StringIO()
    if rows:
        writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if v is None else v) for k, v in r.items()})
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@api.get("/export/utilization.csv")
async def export_utilization_csv(
    dimension: str = Query("user", pattern="^(department|group|manager|user)$"),
    days: int = 30,
):
    rows = await dashboard_breakdown(dimension=dimension, days=days)
    flat = [
        {
            "dimension": dimension,
            "name": r["name"],
            "email": r.get("email") or "",
            "tokens": r["tokens"],
            "input_tokens": r["input_tokens"],
            "output_tokens": r["output_tokens"],
            "cost_usd": r["cost_usd"],
            "events": r["events"],
            "user_count": r["user_count"],
        }
        for r in rows
    ]
    return _csv_response(flat, f"utilization-{dimension}-{days}d.csv")


@api.get("/export/budgets.csv")
async def export_budgets_csv():
    budgets = await list_budgets()
    flat = [
        {
            "group": b.get("scope_name"),
            "department": b.get("department_name"),
            "manager": b.get("manager_name"),
            "manager_email": b.get("manager_email"),
            "limit_usd": b["limit_usd"],
            "spent_usd": b["spent_usd"],
            "remaining_usd": b["remaining_usd"],
            "pct_used": b["pct_used"],
            "status": b["status"],
            "period": b.get("period"),
        }
        for b in budgets
    ]
    return _csv_response(flat, "budgets-snapshot.csv")


@api.get("/export/events.csv")
async def export_events_csv(limit: int = 500, source: str | None = None):
    docs = await recent_events(limit=limit, source=source)
    flat = [
        {
            "timestamp": d["timestamp"],
            "source": d["source"],
            "user_name": d.get("user_name") or "",
            "user_email": d.get("user_email") or "",
            "department": d.get("department_name") or "",
            "group": d.get("group_name") or "",
            "model": d.get("model"),
            "input_tokens": d.get("input_tokens", 0),
            "output_tokens": d.get("output_tokens", 0),
            "cache_read_tokens": d.get("cache_read_tokens", 0),
            "cache_creation_tokens": d.get("cache_creation_tokens", 0),
            "total_tokens": d.get("total_tokens", 0),
            "cost_usd": d.get("cost_usd", 0),
            "session_id": d.get("session_id"),
        }
        for d in docs
    ]
    return _csv_response(flat, "events.csv")


# ---------------------------------------------------------------------------
# OTEL raw audit (staging) — replayable archive of every OTEL payload
# ---------------------------------------------------------------------------
@api.get("/otel-raw")
async def otel_raw_list(limit: int = 25):
    docs = (
        await db.otel_raw.find({}, {"_id": 0, "payload": 0})
        .sort("received_at", -1)
        .to_list(min(max(1, limit), 100))
    )
    return docs


@api.get("/otel-raw/{raw_id}")
async def otel_raw_get(raw_id: str):
    doc = await db.otel_raw.find_one({"id": raw_id}, {"_id": 0})
    if not doc:
        raise HTTPException(status_code=404, detail="Not found")
    return doc


@api.get("/budgets/by-scope")
async def list_budgets_by_scope(scope_type: str = Query("group", pattern="^(org|department|group|manager|user)$"), threshold: int = 0):
    """Return budgets for a given hierarchy level with MTD spend; optional threshold filter (pct_used >= N).

    Spend is split by source: realtime OTEL events vs the Anthropic Admin daily pull (which is 1 day late).
    """
    raw = await db.budgets.find({"scope_type": scope_type}, {"_id": 0}).to_list(5000)
    if scope_type == "org":
        # org has no parent scope id mapping; aggregate full month spend
        start_iso, end_iso = _month_window()
        agg = await db.usage_events.aggregate([
            {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
            {"$group": {
                "_id": None,
                "spent": {"$sum": "$cost_usd"},
                "spent_otel": {"$sum": {"$cond": [{"$eq": ["$source", "OTEL"]}, "$cost_usd", 0]}},
                "spent_api": {"$sum": {"$cond": [{"$eq": ["$source", "API"]}, "$cost_usd", 0]}},
            }},
        ]).to_list(1)
        a = agg[0] if agg else {"spent": 0, "spent_otel": 0, "spent_api": 0}
        out = []
        for b in raw:
            limit = float(b["limit_usd"] or 0)
            spent = round(float(a.get("spent", 0)), 2)
            pct = (spent / limit * 100) if limit > 0 else 0
            status = "over" if pct >= 100 else "warning" if pct >= 80 else "healthy"
            out.append({**b, "spent_usd": spent, "spent_otel_usd": round(float(a.get("spent_otel", 0)), 2), "spent_api_usd": round(float(a.get("spent_api", 0)), 2), "remaining_usd": round(max(0.0, limit - spent), 2), "pct_used": round(pct, 2), "status": status, "scope_name": b.get("scope_name") or "Organisation"})
        return out

    field_map = {"department": "department_id", "group": "group_id", "manager": "manager_id", "user": "user_id"}
    start_iso, end_iso = _month_window()
    rows = await db.usage_events.aggregate([
        {"$match": {"timestamp": {"$gte": start_iso, "$lte": end_iso}}},
        {"$group": {
            "_id": f"${field_map[scope_type]}",
            "spent": {"$sum": "$cost_usd"},
            "spent_otel": {"$sum": {"$cond": [{"$eq": ["$source", "OTEL"]}, "$cost_usd", 0]}},
            "spent_api": {"$sum": {"$cond": [{"$eq": ["$source", "API"]}, "$cost_usd", 0]}},
        }},
    ]).to_list(5000)
    spend = {r["_id"]: r for r in rows}

    name_lookup_coll = {"department": db.departments, "group": db.groups, "manager": db.managers, "user": db.users}[scope_type]
    name_docs = {d["id"]: d for d in await name_lookup_coll.find({}, {"_id": 0}).to_list(5000)}
    depts = {d["id"]: d["name"] for d in await db.departments.find({}, {"_id": 0}).to_list(500)}

    out = []
    for b in raw:
        s = spend.get(b["scope_id"], {})
        spent = round(float(s.get("spent", 0)), 2)
        limit = float(b["limit_usd"] or 0)
        pct = (spent / limit * 100) if limit > 0 else 0
        status = "over" if pct >= 100 else "warning" if pct >= 80 else "healthy"
        meta = name_docs.get(b["scope_id"]) or {}
        out.append({
            **b,
            "scope_name": meta.get("name") or b.get("scope_name") or "Unassigned",
            "email": meta.get("email"),
            "department_name": depts.get(b.get("department_id")),
            "spent_usd": spent,
            "spent_otel_usd": round(float(s.get("spent_otel", 0)), 2),
            "spent_api_usd": round(float(s.get("spent_api", 0)), 2),
            "remaining_usd": round(max(0.0, limit - spent), 2),
            "pct_used": round(pct, 2),
            "status": status,
        })
    if threshold > 0:
        out = [r for r in out if r["pct_used"] >= threshold]
    out.sort(key=lambda r: r["pct_used"], reverse=True)
    return out


# ---------------------------------------------------------------------------
# Org-level budget + top-down cascade
# ---------------------------------------------------------------------------
class OrgBudgetPayload(BaseModel):
    limit_usd: float


@api.post("/budgets/org")
async def set_org_budget(payload: OrgBudgetPayload):
    """Set the single organisation-wide monthly budget."""
    now = now_iso()
    await db.budgets.update_one(
        {"scope_type": "org", "scope_id": "org"},
        {
            "$set": {
                "limit_usd": float(payload.limit_usd),
                "scope_name": "Organisation",
                "period": "monthly",
                "source": "admin",
                "updated_at": now,
            },
            "$setOnInsert": {"id": str(uuid.uuid4()), "scope_type": "org", "currency": "USD", "created_at": now},
        },
        upsert=True,
    )
    return {"ok": True, "limit_usd": float(payload.limit_usd)}


@api.post("/budgets/cascade")
async def cascade_budgets():
    """Top-down allocate the org budget down to department / group / manager / user.

    Allocation method: proportional to user-count at each level (the simple, intuitive split
    that mirrors the example "$20K / 40 engineers = $500 each").
    """
    org = await db.budgets.find_one({"scope_type": "org", "scope_id": "org"})
    if not org:
        raise HTTPException(status_code=400, detail="Set an org budget first via POST /api/budgets/org")
    org_limit = float(org["limit_usd"])
    now = now_iso()

    all_users = await db.users.find({}, {"_id": 0}).to_list(5000)
    total_users = len(all_users) or 1
    per_user = round(org_limit / total_users, 2)

    departments = await db.departments.find({}, {"_id": 0}).to_list(500)
    groups = await db.groups.find({}, {"_id": 0}).to_list(500)
    managers = await db.managers.find({}, {"_id": 0}).to_list(500)

    users_per_dept: dict[str, int] = {}
    users_per_group: dict[str, int] = {}
    users_per_mgr: dict[str, int] = {}
    for u in all_users:
        if u.get("department_id"):
            users_per_dept[u["department_id"]] = users_per_dept.get(u["department_id"], 0) + 1
        if u.get("group_id"):
            users_per_group[u["group_id"]] = users_per_group.get(u["group_id"], 0) + 1
        if u.get("manager_id"):
            users_per_mgr[u["manager_id"]] = users_per_mgr.get(u["manager_id"], 0) + 1

    dept_n, grp_n, mgr_n, user_n = 0, 0, 0, 0

    for d in departments:
        share = round(users_per_dept.get(d["id"], 0) * per_user, 2)
        await db.budgets.update_one(
            {"scope_type": "department", "scope_id": d["id"]},
            {"$set": {"limit_usd": share, "scope_name": d["name"], "department_id": d["id"], "period": "monthly", "source": "cascaded", "updated_at": now},
             "$setOnInsert": {"id": str(uuid.uuid4()), "scope_type": "department", "currency": "USD", "created_at": now}},
            upsert=True,
        )
        dept_n += 1

    for g in groups:
        share = round(users_per_group.get(g["id"], 0) * per_user, 2)
        await db.budgets.update_one(
            {"scope_type": "group", "scope_id": g["id"]},
            {"$set": {"limit_usd": share, "scope_name": g["name"], "department_id": g.get("department_id"), "period": "monthly", "source": "cascaded", "updated_at": now},
             "$setOnInsert": {"id": str(uuid.uuid4()), "scope_type": "group", "currency": "USD", "created_at": now}},
            upsert=True,
        )
        grp_n += 1

    for m in managers:
        share = round(users_per_mgr.get(m["id"], 0) * per_user, 2)
        await db.budgets.update_one(
            {"scope_type": "manager", "scope_id": m["id"]},
            {"$set": {"limit_usd": share, "scope_name": m["name"], "department_id": m.get("department_id"), "period": "monthly", "source": "cascaded", "updated_at": now},
             "$setOnInsert": {"id": str(uuid.uuid4()), "scope_type": "manager", "currency": "USD", "created_at": now}},
            upsert=True,
        )
        mgr_n += 1

    for u in all_users:
        await db.budgets.update_one(
            {"scope_type": "user", "scope_id": u["id"]},
            {"$set": {"limit_usd": per_user, "scope_name": u["name"], "department_id": u.get("department_id"), "period": "monthly", "source": "cascaded", "updated_at": now},
             "$setOnInsert": {"id": str(uuid.uuid4()), "scope_type": "user", "currency": "USD", "created_at": now}},
            upsert=True,
        )
        user_n += 1

    return {"org_limit_usd": org_limit, "per_user_share": per_user, "departments": dept_n, "groups": grp_n, "managers": mgr_n, "users": user_n}


# ---------------------------------------------------------------------------
# Adoption inventory: OTEL (real-time) vs Anthropic Admin (1-day late)
# ---------------------------------------------------------------------------
@api.get("/adoption/summary")
async def adoption_summary(days: int = 30):
    """Tell admins who has actually adopted Claude, and via which channel.

    - OTEL: users with at least one source=OTEL event in the last N days (real-time).
    - API:  users with at least one source=API event in the last N days.
    - Anthropic: workspace_ids seen in the Anthropic Admin pull (1 day late, no per-user mapping).
    """
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    pipeline = [
        {"$match": {"timestamp": {"$gte": since}}},
        {"$group": {
            "_id": "$user_id",
            "otel_events": {"$sum": {"$cond": [{"$eq": ["$source", "OTEL"]}, 1, 0]}},
            "api_events": {"$sum": {"$cond": [{"$eq": ["$source", "API"]}, 1, 0]}},
            "last_seen": {"$max": "$timestamp"},
        }},
    ]
    rows = await db.usage_events.aggregate(pipeline).to_list(5000)
    by_user = {r["_id"]: r for r in rows}

    total_users = await db.users.count_documents({})
    otel_only = sum(1 for r in rows if r["otel_events"] > 0 and r["api_events"] == 0)
    api_only = sum(1 for r in rows if r["api_events"] > 0 and r["otel_events"] == 0)
    both = sum(1 for r in rows if r["otel_events"] > 0 and r["api_events"] > 0)
    any_active = otel_only + api_only + both
    silent = max(0, total_users - any_active)

    anth_workspaces = await db.anthropic_buckets.distinct("workspace_id")
    anth_workspaces = [w for w in anth_workspaces if w]

    # Sample list: top 10 users by activity
    users = await db.users.find({"id": {"$in": list(by_user.keys())[:50]}}, {"_id": 0}).to_list(60)
    user_lookup = {u["id"]: u for u in users}
    sample = []
    for r in sorted(rows, key=lambda x: x.get("last_seen", ""), reverse=True)[:10]:
        u = user_lookup.get(r["_id"])
        if not u:
            continue
        channels = []
        if r["otel_events"] > 0:
            channels.append("OTEL")
        if r["api_events"] > 0:
            channels.append("API")
        sample.append({
            "name": u.get("name"),
            "email": u.get("email"),
            "channels": channels,
            "otel_events": r["otel_events"],
            "api_events": r["api_events"],
            "last_seen": r.get("last_seen"),
        })

    return {
        "window_days": days,
        "total_users": total_users,
        "any_active": any_active,
        "adoption_pct": round((any_active / total_users * 100) if total_users else 0, 1),
        "otel_only": otel_only,
        "api_only": api_only,
        "both_channels": both,
        "silent": silent,
        "anthropic_workspaces_seen": len(anth_workspaces),
        "anthropic_sync_lag_note": "Anthropic Admin pull lags by ~24h. OTEL is real-time. Use OTEL to verify same-day activity.",
        "recent_active": sample,
    }


@api.get("/adoption/silent")
async def adoption_silent(days: int = 7):
    """Identify silent users (zero events in the last N days) grouped by their manager."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    active_ids = set(await db.usage_events.distinct("user_id", {"timestamp": {"$gte": since}}))
    users = await db.users.find({}, {"_id": 0}).to_list(5000)
    silent_users = [u for u in users if u["id"] not in active_ids]

    managers = {m["id"]: m for m in await db.managers.find({}, {"_id": 0}).to_list(500)}
    departments = {d["id"]: d["name"] for d in await db.departments.find({}, {"_id": 0}).to_list(500)}
    groups = {g["id"]: g["name"] for g in await db.groups.find({}, {"_id": 0}).to_list(500)}

    by_manager: dict[str, dict] = {}
    for u in silent_users:
        mgr_id = u.get("manager_id")
        mgr = managers.get(mgr_id) if mgr_id else None
        key = mgr_id or "unassigned"
        bucket = by_manager.setdefault(key, {
            "manager_id": mgr_id,
            "manager_name": mgr["name"] if mgr else "Unassigned",
            "manager_email": mgr["email"] if mgr else None,
            "department_name": departments.get(mgr["department_id"]) if mgr else None,
            "silent_users": [],
        })
        bucket["silent_users"].append({
            "name": u.get("name"),
            "email": u.get("email"),
            "group_name": groups.get(u.get("group_id")),
            "title": u.get("title"),
        })

    out = sorted(by_manager.values(), key=lambda x: len(x["silent_users"]), reverse=True)
    out = [m for m in out if m["silent_users"]]
    return {
        "window_days": days,
        "total_silent": len(silent_users),
        "total_users": len(users),
        "silent_pct": round((len(silent_users) / len(users) * 100) if users else 0, 1),
        "by_manager": out,
    }


@api.post("/notifications/silent-nag")
async def notif_silent_nag(days: int = 7):
    """Send a weekly silent-users digest to the configured email + Teams channels.

    One roll-up message per channel listing every manager and their silent reports.
    """
    data = await adoption_silent(days=days)
    if data["total_silent"] == 0:
        return {"sent": False, "reason": "no silent users"}

    title = f"Claude adoption nag · {data['total_silent']} silent users ({data['silent_pct']}%)"

    html_rows = ""
    for m in data["by_manager"]:
        users_html = "".join(f"<li>{u['name']} &lt;{u['email']}&gt; — {u.get('group_name') or '—'}</li>" for u in m["silent_users"])
        html_rows += (
            f"<h4>{m['manager_name']} <span style='color:#64748b'>({m['manager_email'] or '—'})</span> · "
            f"{len(m['silent_users'])} silent</h4><ul>{users_html}</ul>"
        )
    html = f"<h2>{title}</h2><p>{data['total_silent']} of {data['total_users']} users ({data['silent_pct']}%) sent zero tokens in the last {days} days.</p>{html_rows}"

    docs = {d["_id"]: d for d in await db.notifications.find({}).to_list(20)}
    em = docs.get("email") or {}
    tm = docs.get("teams") or {}
    result = {"email": "skipped", "teams": "skipped", "total_silent": data["total_silent"], "managers": len(data["by_manager"])}

    if em.get("api_key") and em.get("from_email") and em.get("to_emails"):
        try:
            async with _httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    "https://api.resend.com/emails",
                    headers={"Authorization": f"Bearer {em['api_key']}", "Content-Type": "application/json"},
                    json={"from": em["from_email"], "to": em["to_emails"], "subject": title, "html": html},
                )
            result["email"] = "sent" if r.status_code < 300 else f"failed:{r.status_code}"
        except Exception as e:
            result["email"] = f"error:{str(e)[:80]}"

    if tm.get("webhook_url"):
        try:
            card = {
                "@type": "MessageCard",
                "@context": "http://schema.org/extensions",
                "summary": title,
                "themeColor": "FF3B30",
                "title": title,
                "text": f"{data['total_silent']} of {data['total_users']} users ({data['silent_pct']}%) sent zero tokens in {days}d.",
                "sections": [{
                    "title": m["manager_name"],
                    "facts": [{"name": u["name"], "value": f"{u['email']} · {u.get('group_name') or '—'}"} for u in m["silent_users"][:10]],
                } for m in data["by_manager"][:10]],
            }
            async with _httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(tm["webhook_url"], json=card)
            result["teams"] = "sent" if r.status_code < 300 else f"failed:{r.status_code}"
        except Exception as e:
            result["teams"] = f"error:{str(e)[:80]}"

    await db.notifications.update_one({"_id": "silent_nag"}, {"$set": {"last_sent_at": now_iso(), "result": result}}, upsert=True)
    return result


# ---------------------------------------------------------------------------
# Notifications (email via Resend, Microsoft Teams via incoming webhook)
# ---------------------------------------------------------------------------
class NotifEmailConfig(BaseModel):
    provider: str = "resend"        # "resend" | "smtp" | "disabled"
    api_key: str | None = None
    from_email: str | None = None
    to_emails: list[str] = []
    mode: str = "instant"           # "instant" | "daily" | "off"
    digest_hour_utc: int = 9


class NotifTeamsConfig(BaseModel):
    webhook_url: str | None = None
    mode: str = "instant"
    digest_hour_utc: int = 9


@api.get("/notifications/config")
async def notif_get():
    docs = {d["_id"]: d for d in await db.notifications.find({}).to_list(20)}
    em = docs.get("email") or {}
    tm = docs.get("teams") or {}
    return {
        "email": {
            "configured": bool(em.get("api_key") and em.get("from_email") and em.get("to_emails")),
            "provider": em.get("provider"),
            "from_email": em.get("from_email"),
            "to_emails": em.get("to_emails", []),
            "masked_key": (em.get("api_key", "")[:6] + "…") if em.get("api_key") else None,
            "mode": em.get("mode", "instant"),
            "digest_hour_utc": em.get("digest_hour_utc", 9),
            "last_digest_at": em.get("last_digest_at"),
        },
        "teams": {
            "configured": bool(tm.get("webhook_url")),
            "masked_url": (tm.get("webhook_url", "")[:34] + "…") if tm.get("webhook_url") else None,
            "mode": tm.get("mode", "instant"),
            "digest_hour_utc": tm.get("digest_hour_utc", 9),
            "last_digest_at": tm.get("last_digest_at"),
        },
    }


@api.post("/notifications/email")
async def notif_set_email(cfg: NotifEmailConfig):
    if cfg.provider not in ("resend", "smtp", "disabled"):
        raise HTTPException(status_code=400, detail="provider must be resend|smtp|disabled")
    if cfg.mode not in ("instant", "daily", "off"):
        raise HTTPException(status_code=400, detail="mode must be instant|daily|off")
    if not (0 <= int(cfg.digest_hour_utc) <= 23):
        raise HTTPException(status_code=400, detail="digest_hour_utc must be 0..23")
    await db.notifications.update_one(
        {"_id": "email"},
        {"$set": {
            "provider": cfg.provider,
            "api_key": cfg.api_key,
            "from_email": cfg.from_email,
            "to_emails": cfg.to_emails,
            "mode": cfg.mode,
            "digest_hour_utc": int(cfg.digest_hour_utc),
            "updated_at": now_iso(),
        }},
        upsert=True,
    )
    return {"configured": True, "mode": cfg.mode, "digest_hour_utc": cfg.digest_hour_utc}


@api.post("/notifications/teams")
async def notif_set_teams(cfg: NotifTeamsConfig):
    if cfg.mode not in ("instant", "daily", "off"):
        raise HTTPException(status_code=400, detail="mode must be instant|daily|off")
    await db.notifications.update_one(
        {"_id": "teams"},
        {"$set": {
            "webhook_url": cfg.webhook_url,
            "mode": cfg.mode,
            "digest_hour_utc": int(cfg.digest_hour_utc),
            "updated_at": now_iso(),
        }},
        upsert=True,
    )
    return {"configured": bool(cfg.webhook_url), "mode": cfg.mode}


@api.post("/notifications/test")
async def notif_test():
    summary = await _send_notifications(
        title="Token Monitor · test notification",
        text="If you see this, your notification channels are wired up correctly.",
        request=None,
    )
    return summary


async def _send_notifications(title: str, text: str, request: dict | None) -> dict:
    """Best-effort fan-out to email + Teams for INSTANT-mode channels."""
    result = {"email": "skipped", "teams": "skipped"}
    docs = {d["_id"]: d for d in await db.notifications.find({}).to_list(20)}
    em = docs.get("email") or {}
    tm = docs.get("teams") or {}

    # Resend email (only if mode=instant)
    if em.get("mode", "instant") == "instant" and em.get("provider") == "resend" and em.get("api_key") and em.get("from_email") and em.get("to_emails"):
        try:
            html = f"<h2>{title}</h2><p>{text}</p>"
            if request:
                html += (
                    f"<table><tr><td>Group</td><td>{request.get('group_name')}</td></tr>"
                    f"<tr><td>Manager</td><td>{request.get('manager_name')} ({request.get('manager_email')})</td></tr>"
                    f"<tr><td>Current</td><td>${request.get('current_limit')}</td></tr>"
                    f"<tr><td>Requested</td><td>${request.get('requested_limit')}</td></tr>"
                    f"<tr><td>Reason</td><td>{request.get('reason')}</td></tr></table>"
                )
            async with _httpx.AsyncClient(timeout=12.0) as client:
                r = await client.post(
                    "https://api.resend.com/emails",
                    headers={"Authorization": f"Bearer {em['api_key']}", "Content-Type": "application/json"},
                    json={
                        "from": em["from_email"],
                        "to": em["to_emails"],
                        "subject": title,
                        "html": html,
                    },
                )
            result["email"] = "sent" if r.status_code < 300 else f"failed:{r.status_code}"
        except Exception as e:
            result["email"] = f"error:{str(e)[:80]}"

    # Microsoft Teams incoming webhook (only if mode=instant)
    if tm.get("mode", "instant") == "instant" and tm.get("webhook_url"):
        try:
            card = {
                "@type": "MessageCard",
                "@context": "http://schema.org/extensions",
                "summary": title,
                "themeColor": "0D3D2E",
                "title": title,
                "text": text,
            }
            if request:
                card["sections"] = [{
                    "facts": [
                        {"name": "Group", "value": str(request.get("group_name") or "")},
                        {"name": "Manager", "value": f"{request.get('manager_name')} ({request.get('manager_email')})"},
                        {"name": "Current", "value": f"${request.get('current_limit')}"},
                        {"name": "Requested", "value": f"${request.get('requested_limit')}"},
                        {"name": "Reason", "value": str(request.get("reason") or "")},
                    ]
                }]
            async with _httpx.AsyncClient(timeout=12.0) as client:
                r = await client.post(tm["webhook_url"], json=card)
            result["teams"] = "sent" if r.status_code < 300 else f"failed:{r.status_code}"
        except Exception as e:
            result["teams"] = f"error:{str(e)[:80]}"

    return result


# ---------------------------------------------------------------------------
# Daily digest (sends a single summary email / Teams card per day)
# ---------------------------------------------------------------------------
_digest_state = {"task": None}


async def _build_digest_24h() -> dict:
    """Aggregate budget-request activity from the last 24h for the digest."""
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
    created = await db.budget_requests.find({"created_at": {"$gte": since}}, {"_id": 0}).sort("created_at", -1).to_list(200)
    decided = await db.budget_requests.find({"decided_at": {"$gte": since}}, {"_id": 0}).sort("decided_at", -1).to_list(200)
    pending = await db.budget_requests.count_documents({"status": "pending"})
    return {
        "window": "last 24h",
        "created": created,
        "decided": decided,
        "pending_total": pending,
    }


def _digest_text(d: dict) -> tuple[str, str, str]:
    """Return (title, plaintext, html) for the digest payload."""
    n_new = len(d["created"])
    n_decided = len(d["decided"])
    title = f"Token Monitor digest · {n_new} new · {n_decided} decided · {d['pending_total']} pending"
    plain = (
        f"Last 24h: {n_new} new request(s), {n_decided} decision(s).\n"
        f"Currently pending: {d['pending_total']}.\n"
    )
    rows_new = "".join(
        f"<tr><td>{r.get('group_name')}</td><td>{r.get('manager_name')}</td>"
        f"<td>${r.get('current_limit'):.0f} → ${r.get('requested_limit'):.0f}</td>"
        f"<td>{r.get('reason')}</td></tr>"
        for r in d["created"]
    )
    rows_dec = "".join(
        f"<tr><td>{r.get('group_name')}</td><td>{r.get('status','').upper()}</td>"
        f"<td>${r.get('requested_limit'):.0f}</td><td>{r.get('decided_by') or '—'}</td></tr>"
        for r in d["decided"]
    )
    html = f"""
    <h2>{title}</h2>
    <p>{plain.replace(chr(10), '<br/>')}</p>
    <h3>New requests ({n_new})</h3>
    {('<table border="1" cellpadding="6"><tr><th>Group</th><th>Manager</th><th>Change</th><th>Reason</th></tr>' + rows_new + '</table>') if rows_new else '<p><em>None</em></p>'}
    <h3>Decisions ({n_decided})</h3>
    {('<table border="1" cellpadding="6"><tr><th>Group</th><th>Status</th><th>Limit</th><th>By</th></tr>' + rows_dec + '</table>') if rows_dec else '<p><em>None</em></p>'}
    """
    return title, plain, html


async def _send_digest(channel: str) -> dict:
    """Send the digest right now to ONE channel ('email' or 'teams'), regardless of schedule."""
    doc = await db.notifications.find_one({"_id": channel})
    if not doc:
        return {"sent": False, "reason": "not configured"}
    d = await _build_digest_24h()
    title, plain, html = _digest_text(d)
    sent_status = "skipped"
    try:
        if channel == "email" and doc.get("api_key") and doc.get("from_email") and doc.get("to_emails"):
            async with _httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(
                    "https://api.resend.com/emails",
                    headers={"Authorization": f"Bearer {doc['api_key']}", "Content-Type": "application/json"},
                    json={"from": doc["from_email"], "to": doc["to_emails"], "subject": title, "html": html},
                )
            sent_status = "sent" if r.status_code < 300 else f"failed:{r.status_code}"
        elif channel == "teams" and doc.get("webhook_url"):
            card = {
                "@type": "MessageCard",
                "@context": "http://schema.org/extensions",
                "summary": title,
                "themeColor": "0D3D2E",
                "title": title,
                "text": plain.replace("\n", "  \n"),
            }
            if d["created"]:
                card["sections"] = [{
                    "title": "New requests",
                    "facts": [
                        {"name": r.get("group_name", ""),
                         "value": f"{r.get('manager_name','')} · ${r.get('current_limit'):.0f} → ${r.get('requested_limit'):.0f} · {r.get('reason','')}"}
                        for r in d["created"][:10]
                    ],
                }]
            async with _httpx.AsyncClient(timeout=15.0) as client:
                r = await client.post(doc["webhook_url"], json=card)
            sent_status = "sent" if r.status_code < 300 else f"failed:{r.status_code}"
    except Exception as e:
        sent_status = f"error:{str(e)[:80]}"

    if sent_status == "sent":
        await db.notifications.update_one({"_id": channel}, {"$set": {"last_digest_at": now_iso()}})

    return {"channel": channel, "status": sent_status, "summary": {"new": len(d["created"]), "decided": len(d["decided"]), "pending": d["pending_total"]}}


@api.post("/notifications/digest")
async def notif_send_digest_now(channel: str = Query("email", pattern="^(email|teams)$")):
    return await _send_digest(channel)


async def _digest_loop():
    """Wake every minute; fire daily digests for channels in 'daily' mode,
    and the weekly silent-users nag every Monday at 09:00 UTC."""
    while True:
        try:
            now = datetime.now(timezone.utc)
            today_iso = now.date().isoformat()
            cur_hour = now.hour
            for channel in ("email", "teams"):
                doc = await db.notifications.find_one({"_id": channel})
                if not doc or doc.get("mode") != "daily":
                    continue
                if int(doc.get("digest_hour_utc", 9)) != cur_hour:
                    continue
                last = doc.get("last_digest_at")
                if last and last.startswith(today_iso):
                    continue
                result = await _send_digest(channel)
                logger.info("Daily digest %s: %s", channel, result)

            # Weekly silent-users nag (Monday 09:00 UTC, once a day max)
            if now.weekday() == 0 and cur_hour == 9:
                snag = await db.notifications.find_one({"_id": "silent_nag"})
                last_sent = (snag or {}).get("last_sent_at") or ""
                if not last_sent.startswith(today_iso):
                    try:
                        r = await notif_silent_nag(days=7)
                        logger.info("Weekly silent-users nag: %s", r)
                    except Exception as e:
                        logger.exception("Silent-nag failed: %s", e)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.exception("Digest loop error: %s", e)
        await asyncio.sleep(60)


# ---------------------------------------------------------------------------
# Reseed (dev convenience)
# ---------------------------------------------------------------------------
@api.post("/admin/reseed")
async def reseed():
    await db.usage_events.delete_many({})
    await db.users.delete_many({})
    await db.managers.delete_many({})
    await db.groups.delete_many({})
    await db.departments.delete_many({})
    await db.budgets.delete_many({})
    await db.budget_requests.delete_many({})
    seeded = await ensure_seed(db)
    return {"seeded": seeded}


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------
@app.on_event("startup")
async def on_startup():
    try:
        seeded = await ensure_seed(db)
        if seeded:
            logger.info("Demo organisation + usage seeded.")
        else:
            logger.info("Existing data found; skipping seed.")
    except Exception as e:
        logger.exception("Seed failed: %s", e)

    # auto-start live OTEL simulator for the demo
    if os.environ.get("DISABLE_SIM", "").lower() not in ("1", "true", "yes"):
        _simulator_state["enabled"] = True
        _simulator_state["task"] = asyncio.create_task(_simulator_loop())

    # daily Anthropic Admin pull at 02:00 UTC
    _scheduler_state["task"] = asyncio.create_task(_daily_scheduler())

    # hourly digest scheduler (sends at each channel's configured hour)
    _digest_state["task"] = asyncio.create_task(_digest_loop())


@app.on_event("shutdown")
async def on_shutdown():
    _simulator_state["enabled"] = False
    if _simulator_state.get("task"):
        _simulator_state["task"].cancel()
    if _scheduler_state.get("task"):
        _scheduler_state["task"].cancel()
    if _digest_state.get("task"):
        _digest_state["task"].cancel()
    client.close()


app.include_router(api)

# Mount integrations (Grip + Rippling) under the same /api prefix
app.include_router(build_grip_router(db), prefix="/api")
app.include_router(build_rippling_router(db), prefix="/api")

app.add_middleware(
    CORSMiddleware,
    allow_credentials=True,
    allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)
