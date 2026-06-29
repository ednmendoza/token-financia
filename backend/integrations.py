"""Grip Security SSPM + Rippling HRIS integration endpoints.

Both routers follow the same shape used by /api/anthropic/*:
- GET  /config       — current connection status (masked, no secrets returned)
- POST /config       — save & validate credentials (calls a live test)
- DELETE /config     — disconnect
- POST /test         — re-test existing creds
- POST /sync         — pull census (or push, in Grip's case)
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, File, HTTPException, UploadFile
from motor.motor_asyncio import AsyncIOMotorDatabase
from pydantic import BaseModel


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _mask(v: str) -> str:
    if not v:
        return ""
    if len(v) <= 8:
        return v[:2] + "…"
    return v[:6] + "…" + v[-3:]


# ---------------------------------------------------------------------------
# Grip
# ---------------------------------------------------------------------------
class GripConfig(BaseModel):
    client_prefix: str
    access_token: str


def build_grip_router(db: AsyncIOMotorDatabase) -> APIRouter:
    r = APIRouter(prefix="/integrations/grip", tags=["grip"])

    @r.get("/config")
    async def status():
        doc = await db.integrations.find_one({"_id": "grip_sspm"})
        if not doc:
            return {"configured": False}
        return {
            "configured": True,
            "client_prefix": doc.get("client_prefix"),
            "masked_token": _mask(doc.get("access_token", "")),
            "saved_at": doc.get("saved_at"),
            "last_validated_at": doc.get("last_validated_at"),
            "last_sync_at": doc.get("last_sync_at"),
            "last_sync_summary": doc.get("last_sync_summary"),
        }

    @r.post("/config")
    async def save(cfg: GripConfig):
        if not cfg.client_prefix or not cfg.access_token:
            raise HTTPException(status_code=400, detail="client_prefix and access_token required")
        # Validate by hitting a documented Grip endpoint (Get SaaS)
        base = f"https://{cfg.client_prefix}.dep.grip.security/public"
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.get(
                    f"{base}/saa-s",
                    headers={"access-token": cfg.access_token, "Accept": "application/json"},
                )
        except httpx.RequestError as e:
            raise HTTPException(status_code=502, detail=f"Cannot reach Grip: {e}")
        if resp.status_code in (401, 403):
            raise HTTPException(status_code=400, detail=f"Grip rejected credentials ({resp.status_code})")
        if resp.status_code >= 400:
            raise HTTPException(status_code=400, detail=f"Grip returned {resp.status_code}: {resp.text[:200]}")
        now = now_iso()
        await db.integrations.update_one(
            {"_id": "grip_sspm"},
            {"$set": {"client_prefix": cfg.client_prefix, "access_token": cfg.access_token, "saved_at": now, "last_validated_at": now}},
            upsert=True,
        )
        return {"configured": True, "masked_token": _mask(cfg.access_token)}

    @r.delete("/config")
    async def clear():
        await db.integrations.delete_one({"_id": "grip_sspm"})
        return {"configured": False}

    @r.post("/test")
    async def test():
        doc = await db.integrations.find_one({"_id": "grip_sspm"})
        if not doc:
            raise HTTPException(status_code=400, detail="Grip not configured")
        base = f"https://{doc['client_prefix']}.dep.grip.security/public"
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.get(f"{base}/saa-s", headers={"access-token": doc["access_token"]})
        except httpx.RequestError as e:
            raise HTTPException(status_code=502, detail=f"Network error: {e}")
        if resp.status_code >= 400:
            raise HTTPException(status_code=400, detail=f"Grip returned {resp.status_code}")
        await db.integrations.update_one({"_id": "grip_sspm"}, {"$set": {"last_validated_at": now_iso()}})
        return {"ok": True}

    @r.post("/sync-users")
    async def sync_users():
        """Pull user census from Grip into our org tables (upsert by email)."""
        doc = await db.integrations.find_one({"_id": "grip_sspm"})
        if not doc:
            raise HTTPException(status_code=400, detail="Grip not configured")
        base = f"https://{doc['client_prefix']}.dep.grip.security/public"
        headers = {"access-token": doc["access_token"], "Accept": "application/json"}
        upserted = 0
        cursor: str | None = None
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                while True:
                    params: dict = {}
                    if cursor:
                        params["cursor"] = cursor
                    resp = await client.get(f"{base}/users", headers=headers, params=params)
                    if resp.status_code >= 400:
                        raise HTTPException(status_code=400, detail=f"Grip /users returned {resp.status_code}: {resp.text[:200]}")
                    data = resp.json()
                    rows = data.get("results") or data.get("users") or data.get("data") or []
                    for u in rows:
                        email = u.get("email") or u.get("user_email")
                        if not email:
                            continue
                        await db.users.update_one(
                            {"email": email},
                            {"$set": {
                                "email": email,
                                "name": u.get("name") or u.get("display_name") or email.split("@")[0],
                                "grip_user_id": u.get("id") or u.get("user_id"),
                                "source": "grip",
                            }},
                            upsert=True,
                        )
                        upserted += 1
                    cursor = data.get("next_cursor")
                    if not cursor or not rows:
                        break
        except httpx.RequestError as e:
            raise HTTPException(status_code=502, detail=f"Network error: {e}")
        summary = {"upserted": upserted}
        await db.integrations.update_one(
            {"_id": "grip_sspm"},
            {"$set": {"last_sync_at": now_iso(), "last_sync_summary": summary}},
        )
        return summary

    @r.post("/push-usage")
    async def push_usage(date_str: str | None = None):
        """Push yesterday's per-user token aggregates to Grip."""
        doc = await db.integrations.find_one({"_id": "grip_sspm"})
        if not doc:
            raise HTTPException(status_code=400, detail="Grip not configured")
        # Build yesterday's aggregate
        from datetime import timedelta
        day = (datetime.now(timezone.utc) - timedelta(days=1)).date().isoformat() if not date_str else date_str
        start = day + "T00:00:00+00:00"
        end = day + "T23:59:59+00:00"
        agg = await db.usage_events.aggregate([
            {"$match": {"timestamp": {"$gte": start, "$lte": end}}},
            {"$group": {"_id": "$user_id", "tokens": {"$sum": "$total_tokens"}, "cost": {"$sum": "$cost_usd"}}},
        ]).to_list(5000)
        ids = [r["_id"] for r in agg]
        users = {u["id"]: u for u in await db.users.find({"id": {"$in": ids}}, {"_id": 0}).to_list(5000)}
        rows = [
            {
                "email": users.get(r["_id"], {}).get("email"),
                "tokens": int(r["tokens"]),
                "cost_usd": round(float(r["cost"]), 2),
            }
            for r in agg
            if users.get(r["_id"])
        ]
        base = f"https://{doc['client_prefix']}.dep.grip.security/public"
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    f"{base}/usage",
                    headers={"access-token": doc["access_token"], "Content-Type": "application/json"},
                    json={"date": day, "rows": rows},
                )
        except httpx.RequestError as e:
            raise HTTPException(status_code=502, detail=f"Network error: {e}")
        if resp.status_code >= 400:
            raise HTTPException(
                status_code=resp.status_code,
                detail=f"Grip /usage returned {resp.status_code}: {resp.text[:200]}",
            )
        return {"pushed_rows": len(rows), "date": day}

    return r


# ---------------------------------------------------------------------------
# Rippling
# ---------------------------------------------------------------------------
class RipplingConfig(BaseModel):
    api_token: str


RIPPLING_BASE = "https://api.rippling.com/platform/api"


def build_rippling_router(db: AsyncIOMotorDatabase) -> APIRouter:
    r = APIRouter(prefix="/integrations/rippling", tags=["rippling"])

    @r.get("/config")
    async def status():
        doc = await db.integrations.find_one({"_id": "rippling_hris"})
        if not doc:
            return {"configured": False}
        return {
            "configured": True,
            "masked_token": _mask(doc.get("api_token", "")),
            "saved_at": doc.get("saved_at"),
            "last_validated_at": doc.get("last_validated_at"),
            "last_sync_at": doc.get("last_sync_at"),
            "last_sync_summary": doc.get("last_sync_summary"),
        }

    @r.post("/config")
    async def save(cfg: RipplingConfig):
        if not cfg.api_token:
            raise HTTPException(status_code=400, detail="api_token required")
        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                resp = await client.get(
                    f"{RIPPLING_BASE}/employees?limit=1",
                    headers={"Authorization": f"Bearer {cfg.api_token}", "Accept": "application/json"},
                )
        except httpx.RequestError as e:
            raise HTTPException(status_code=502, detail=f"Cannot reach Rippling: {e}")
        if resp.status_code in (401, 403):
            raise HTTPException(status_code=400, detail=f"Rippling rejected credentials ({resp.status_code})")
        if resp.status_code >= 400:
            raise HTTPException(status_code=400, detail=f"Rippling returned {resp.status_code}: {resp.text[:200]}")
        now = now_iso()
        await db.integrations.update_one(
            {"_id": "rippling_hris"},
            {"$set": {"api_token": cfg.api_token, "saved_at": now, "last_validated_at": now}},
            upsert=True,
        )
        return {"configured": True, "masked_token": _mask(cfg.api_token)}

    @r.delete("/config")
    async def clear():
        await db.integrations.delete_one({"_id": "rippling_hris"})
        return {"configured": False}

    @r.post("/test")
    async def test():
        doc = await db.integrations.find_one({"_id": "rippling_hris"})
        if not doc:
            raise HTTPException(status_code=400, detail="Rippling not configured")
        async with httpx.AsyncClient(timeout=12.0) as client:
            try:
                resp = await client.get(
                    f"{RIPPLING_BASE}/employees?limit=1",
                    headers={"Authorization": f"Bearer {doc['api_token']}"},
                )
            except httpx.RequestError as e:
                raise HTTPException(status_code=502, detail=f"Network error: {e}")
        if resp.status_code >= 400:
            raise HTTPException(status_code=400, detail=f"Rippling returned {resp.status_code}")
        await db.integrations.update_one({"_id": "rippling_hris"}, {"$set": {"last_validated_at": now_iso()}})
        return {"ok": True}

    @r.post("/sync-workers")
    async def sync_workers():
        doc = await db.integrations.find_one({"_id": "rippling_hris"})
        if not doc:
            raise HTTPException(status_code=400, detail="Rippling not configured")
        headers = {"Authorization": f"Bearer {doc['api_token']}", "Accept": "application/json"}
        cursor: str | None = None
        upserted, dept_count, mgr_count = 0, 0, 0
        async with httpx.AsyncClient(timeout=30.0) as client:
            while True:
                params: dict = {"limit": 100}
                if cursor:
                    params["cursor"] = cursor
                try:
                    resp = await client.get(f"{RIPPLING_BASE}/employees", headers=headers, params=params)
                except httpx.RequestError as e:
                    raise HTTPException(status_code=502, detail=f"Network error: {e}")
                if resp.status_code >= 400:
                    raise HTTPException(status_code=400, detail=f"Rippling /employees returned {resp.status_code}: {resp.text[:200]}")
                data = resp.json()
                workers = data.get("data") or data.get("results") or data.get("employees") or []
                for w in workers:
                    email = w.get("work_email") or w.get("email")
                    if not email:
                        continue
                    name = w.get("name") or w.get("display_name") or " ".join(filter(None, [w.get("first_name"), w.get("last_name")])) or email
                    dept_raw = w.get("department")
                    department_name = dept_raw.get("name") if isinstance(dept_raw, dict) else dept_raw
                    mgr_raw = w.get("manager") or {}
                    mgr_email = mgr_raw.get("work_email") or mgr_raw.get("email") if isinstance(mgr_raw, dict) else None

                    department_id = None
                    if department_name:
                        existing = await db.departments.find_one({"name": department_name})
                        if existing:
                            department_id = existing["id"]
                        else:
                            department_id = str(uuid.uuid4())
                            await db.departments.insert_one({"id": department_id, "name": department_name})
                            dept_count += 1

                    manager_id = None
                    if mgr_email:
                        existing_m = await db.managers.find_one({"email": mgr_email})
                        if existing_m:
                            manager_id = existing_m["id"]
                        else:
                            manager_id = str(uuid.uuid4())
                            await db.managers.insert_one({
                                "id": manager_id,
                                "email": mgr_email,
                                "name": mgr_raw.get("name") if isinstance(mgr_raw, dict) else mgr_email,
                                "department_id": department_id,
                                "group_id": None,
                            })
                            mgr_count += 1

                    await db.users.update_one(
                        {"email": email},
                        {"$set": {
                            "email": email,
                            "name": name,
                            "manager_id": manager_id,
                            "department_id": department_id,
                            "group_id": None,
                            "rippling_worker_id": w.get("id"),
                            "title": w.get("title") or w.get("job_title"),
                            "source": "rippling",
                        }, "$setOnInsert": {"id": str(uuid.uuid4())}},
                        upsert=True,
                    )
                    upserted += 1
                cursor = data.get("next_cursor")
                if not cursor or not workers:
                    break
        summary = {"upserted_users": upserted, "new_departments": dept_count, "new_managers": mgr_count}
        await db.integrations.update_one(
            {"_id": "rippling_hris"},
            {"$set": {"last_sync_at": now_iso(), "last_sync_summary": summary}},
        )
        return summary

    @r.post("/csv-import")
    async def csv_import(file: UploadFile = File(...)):
        """Parse a Rippling-style CSV export and upsert into org tables.

        Recognised columns (case-insensitive):
          email | work email
          name | full name | first/last name
          department | dept | org unit
          team | group
          manager email | manager
          title | job title
        """
        raw = await file.read()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            raise HTTPException(status_code=400, detail="Empty CSV")

        def pick(row: dict, *names: str) -> str | None:
            lower = {k.lower().strip(): v for k, v in row.items()}
            for n in names:
                v = lower.get(n.lower())
                if v:
                    return str(v).strip()
            return None

        upserted, dept_count, group_count, mgr_count, skipped = 0, 0, 0, 0, 0
        for row in reader:
            email = pick(row, "work email", "email", "work_email")
            if not email:
                skipped += 1
                continue
            name = (
                pick(row, "name", "full name", "display name")
                or " ".join(filter(None, [pick(row, "first name", "first_name"), pick(row, "last name", "last_name")]))
                or email.split("@")[0]
            )
            dept_name = pick(row, "department", "dept", "org unit", "org_unit")
            group_name = pick(row, "team", "group", "team name", "group name")
            mgr_email = pick(row, "manager email", "manager_email", "manager")
            title = pick(row, "title", "job title", "job_title")

            # Upsert department
            department_id = None
            if dept_name:
                existing = await db.departments.find_one({"name": dept_name})
                if existing:
                    department_id = existing["id"]
                else:
                    department_id = str(uuid.uuid4())
                    await db.departments.insert_one({"id": department_id, "name": dept_name})
                    dept_count += 1

            # Upsert group
            group_id = None
            if group_name:
                q: dict = {"name": group_name}
                if department_id:
                    q["department_id"] = department_id
                existing_g = await db.groups.find_one(q)
                if existing_g:
                    group_id = existing_g["id"]
                else:
                    group_id = str(uuid.uuid4())
                    await db.groups.insert_one(
                        {"id": group_id, "name": group_name, "department_id": department_id, "manager_id": None}
                    )
                    group_count += 1

            # Upsert manager
            manager_id = None
            if mgr_email and "@" in mgr_email:
                existing_m = await db.managers.find_one({"email": mgr_email})
                if existing_m:
                    manager_id = existing_m["id"]
                else:
                    manager_id = str(uuid.uuid4())
                    await db.managers.insert_one(
                        {"id": manager_id, "email": mgr_email, "name": mgr_email.split("@")[0],
                         "department_id": department_id, "group_id": group_id}
                    )
                    mgr_count += 1

            # Upsert user
            await db.users.update_one(
                {"email": email},
                {
                    "$set": {
                        "email": email,
                        "name": name,
                        "department_id": department_id,
                        "group_id": group_id,
                        "manager_id": manager_id,
                        "title": title,
                        "source": "rippling_csv",
                    },
                    "$setOnInsert": {"id": str(uuid.uuid4())},
                },
                upsert=True,
            )
            upserted += 1

        return {
            "upserted_users": upserted,
            "new_departments": dept_count,
            "new_groups": group_count,
            "new_managers": mgr_count,
            "skipped": skipped,
            "columns_seen": reader.fieldnames,
        }

    return r
