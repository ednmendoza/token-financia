"""Backend API tests for AI Token Monitoring Dashboard."""
import os
import uuid

import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL", "https://token-tracker-83.preview.emergentagent.com").rstrip("/")
API = f"{BASE_URL}/api"


@pytest.fixture(scope="session")
def client():
    s = requests.Session()
    s.headers.update({"Content-Type": "application/json"})
    return s


@pytest.fixture(scope="session")
def seeded_users(client):
    r = client.get(f"{API}/org/users", timeout=30)
    assert r.status_code == 200, r.text
    users = r.json()
    assert isinstance(users, list) and len(users) > 0, "No seeded users"
    return users


# --- Health / meta ---------------------------------------------------------
class TestHealth:
    def test_root(self, client):
        r = client.get(f"{API}/", timeout=15)
        assert r.status_code == 200
        assert r.json().get("status") == "ok"

    def test_pricing(self, client):
        r = client.get(f"{API}/pricing", timeout=15)
        assert r.status_code == 200
        assert "claude-sonnet-4-5" in r.json()


# --- Org -------------------------------------------------------------------
class TestOrg:
    def test_departments(self, client):
        r = client.get(f"{API}/org/departments", timeout=15)
        assert r.status_code == 200
        data = r.json()
        assert isinstance(data, list) and len(data) >= 1
        assert "id" in data[0] and "name" in data[0]

    def test_users(self, seeded_users):
        u0 = seeded_users[0]
        for k in ("id", "name", "email", "manager_id", "group_id", "department_id"):
            assert k in u0


# --- Dashboard -------------------------------------------------------------
class TestDashboard:
    @pytest.mark.parametrize("days", [1, 7, 14, 30])
    def test_summary(self, client, days):
        r = client.get(f"{API}/dashboard/summary", params={"days": days}, timeout=20)
        assert r.status_code == 200
        d = r.json()
        for k in ("total_tokens", "cost_usd", "active_users", "top_model", "window_days"):
            assert k in d
        assert d["window_days"] == days
        assert isinstance(d["total_tokens"], int)
        assert isinstance(d["cost_usd"], (int, float))
        # Wider windows should have >= tokens than 1-day
        if days >= 7:
            assert d["total_tokens"] > 0

    def test_timeseries(self, client):
        r = client.get(f"{API}/dashboard/timeseries", params={"days": 14}, timeout=20)
        assert r.status_code == 200
        series = r.json()
        assert isinstance(series, list)
        assert len(series) >= 14
        for row in series:
            for k in ("day", "tokens", "Sonnet", "Opus", "Haiku"):
                assert k in row

    @pytest.mark.parametrize("dim", ["department", "group", "manager", "user"])
    def test_breakdown(self, client, dim):
        r = client.get(f"{API}/dashboard/breakdown", params={"dimension": dim, "days": 30}, timeout=20)
        assert r.status_code == 200
        rows = r.json()
        assert isinstance(rows, list) and len(rows) > 0
        # sorted desc by tokens
        tokens = [row["tokens"] for row in rows]
        assert tokens == sorted(tokens, reverse=True)
        assert rows[0].get("name")

    def test_model_mix(self, client):
        r = client.get(f"{API}/dashboard/model-mix", params={"days": 30}, timeout=20)
        assert r.status_code == 200
        rows = r.json()
        assert isinstance(rows, list) and len(rows) > 0
        assert "model" in rows[0] and "family" in rows[0]

    def test_source_mix(self, client):
        r = client.get(f"{API}/dashboard/source-mix", params={"days": 30}, timeout=20)
        assert r.status_code == 200
        rows = r.json()
        assert isinstance(rows, list) and len(rows) > 0
        sources = {row["source"] for row in rows}
        # Seed produces both API + OTEL
        assert sources.issubset({"API", "OTEL"})


# --- Recent events ---------------------------------------------------------
class TestRecentEvents:
    def test_recent_default(self, client):
        r = client.get(f"{API}/events/recent", params={"limit": 20}, timeout=20)
        assert r.status_code == 200
        rows = r.json()
        assert isinstance(rows, list) and len(rows) > 0
        for k in ("user_name", "department_name", "group_name", "source", "total_tokens"):
            assert k in rows[0]

    @pytest.mark.parametrize("source", ["API", "OTEL"])
    def test_recent_source_filter(self, client, source):
        r = client.get(f"{API}/events/recent", params={"limit": 25, "source": source}, timeout=20)
        assert r.status_code == 200
        rows = r.json()
        assert isinstance(rows, list)
        if rows:
            for row in rows:
                assert row["source"] == source


# --- Ingestion: API --------------------------------------------------------
class TestIngestAPI:
    def test_ingest_valid(self, client, seeded_users):
        email = seeded_users[0]["email"]
        payload = {
            "user_email": email,
            "model": "claude-sonnet-4-5",
            "input_tokens": 1500,
            "output_tokens": 400,
            "cache_read_tokens": 100,
            "cache_creation_tokens": 50,
        }
        r = client.post(f"{API}/ingest/usage", json=payload, timeout=20)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["accepted"] == 1
        assert "event_id" in d
        assert d["cost_usd"] > 0

        # Verify persisted via recent events
        r2 = client.get(f"{API}/events/recent", params={"limit": 50, "source": "API"}, timeout=20)
        ids = [row["id"] for row in r2.json()]
        assert d["event_id"] in ids

    def test_ingest_unknown_email(self, client):
        payload = {
            "user_email": f"TEST_unknown_{uuid.uuid4().hex[:6]}@nowhere.dev",
            "model": "claude-sonnet-4-5",
            "input_tokens": 100,
            "output_tokens": 50,
        }
        r = client.post(f"{API}/ingest/usage", json=payload, timeout=20)
        assert r.status_code == 404


# --- Ingestion: OTEL -------------------------------------------------------
class TestIngestOTEL:
    def test_otel_batch(self, client, seeded_users):
        email = seeded_users[1]["email"] if len(seeded_users) > 1 else seeded_users[0]["email"]
        session_id = f"TEST_otel_{uuid.uuid4().hex[:8]}"
        payload = {
            "resource_attributes": {
                "user.email": email,
                "department": "Engineering",
                "service.name": "claude-code",
            },
            "metrics": [
                {"metric_name": "claude_code.token.usage",
                 "value": 5000,
                 "attributes": {"type": "input", "model": "claude-sonnet-4-5", "session.id": session_id}},
                {"metric_name": "claude_code.token.usage",
                 "value": 1200,
                 "attributes": {"type": "output", "model": "claude-sonnet-4-5", "session.id": session_id}},
                {"metric_name": "claude_code.token.usage",
                 "value": 800,
                 "attributes": {"type": "cacheRead", "model": "claude-sonnet-4-5", "session.id": session_id}},
            ],
        }
        r = client.post(f"{API}/ingest/otel", json=payload, timeout=20)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["accepted_metrics"] == 3
        assert d["events_written"] >= 1

        # Verify there is a source=OTEL event
        r2 = client.get(f"{API}/events/recent", params={"limit": 100, "source": "OTEL"}, timeout=20)
        assert any(row["session_id"] == session_id for row in r2.json())

    def test_otel_skip_unknown(self, client):
        payload = {
            "resource_attributes": {"user.email": f"TEST_unknown_{uuid.uuid4().hex[:6]}@nowhere.dev"},
            "metrics": [
                {"metric_name": "claude_code.token.usage", "value": 100,
                 "attributes": {"type": "input", "model": "claude-sonnet-4-5"}}
            ],
        }
        r = client.post(f"{API}/ingest/otel", json=payload, timeout=20)
        assert r.status_code == 200
        d = r.json()
        assert d["skipped"] >= 1
        assert d["events_written"] == 0


# --- Reseed ----------------------------------------------------------------
class TestReseed:
    def test_reseed(self, client):
        r = client.post(f"{API}/admin/reseed", timeout=60)
        assert r.status_code == 200
        assert r.json().get("seeded") is True
        # Re-verify data exists
        r2 = client.get(f"{API}/org/users", timeout=20)
        assert r2.status_code == 200 and len(r2.json()) > 0
        # Budgets re-seeded with exactly 9 group budgets
        rb = client.get(f"{API}/budgets", timeout=20)
        assert rb.status_code == 200
        assert len(rb.json()) == 9
        # Budget requests cleared
        rr = client.get(f"{API}/budget-requests", timeout=20)
        assert rr.status_code == 200 and rr.json() == []


# --- Budgets (iteration 2) -------------------------------------------------
class TestBudgets:
    def test_list_budgets(self, client):
        r = client.get(f"{API}/budgets", timeout=20)
        assert r.status_code == 200
        rows = r.json()
        assert isinstance(rows, list) and len(rows) == 9
        for b in rows:
            assert b["scope_type"] == "group"
            for k in ("manager_id", "manager_name", "spent_usd", "remaining_usd", "pct_used", "status", "limit_usd"):
                assert k in b
            assert b["status"] in ("healthy", "warning", "over")
            assert isinstance(b["spent_usd"], (int, float))
            assert isinstance(b["pct_used"], (int, float))

    def test_update_budget(self, client):
        rows = client.get(f"{API}/budgets", timeout=20).json()
        target = rows[0]
        new_limit = float(target["limit_usd"]) + 1234.0
        r = client.patch(f"{API}/budgets/{target['id']}", json={"limit_usd": new_limit}, timeout=20)
        assert r.status_code == 200, r.text
        assert r.json() == {"updated": True}
        # Verify persisted
        rows2 = client.get(f"{API}/budgets", timeout=20).json()
        match = next(b for b in rows2 if b["id"] == target["id"])
        assert abs(float(match["limit_usd"]) - new_limit) < 0.01


# --- Budget requests (iteration 2) -----------------------------------------
class TestBudgetRequests:
    @pytest.fixture(scope="class")
    def seed(self, client):
        budgets = client.get(f"{API}/budgets", timeout=20).json()
        b = budgets[0]
        return {"budget": b}

    def test_create_request_valid(self, client, seed):
        b = seed["budget"]
        payload = {
            "group_id": b["scope_id"],
            "manager_id": b["manager_id"],
            "requested_limit": float(b["limit_usd"]) + 5000.0,
            "reason": "TEST_ scaling up team usage",
            "justification": "Demo test",
        }
        r = client.post(f"{API}/budget-requests", json=payload, timeout=20)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["status"] == "pending"
        assert d["current_limit"] == b["limit_usd"]
        assert d["requested_limit"] == payload["requested_limit"]
        assert d["group_id"] == b["scope_id"]
        assert "id" in d

    def test_create_request_bad_limit(self, client, seed):
        b = seed["budget"]
        payload = {
            "group_id": b["scope_id"],
            "manager_id": b["manager_id"],
            "requested_limit": float(b["limit_usd"]) - 100.0,  # lower than current
            "reason": "TEST_ bad",
        }
        r = client.post(f"{API}/budget-requests", json=payload, timeout=20)
        assert r.status_code == 400

    def test_create_request_bad_manager(self, client, seed):
        b = seed["budget"]
        payload = {
            "group_id": b["scope_id"],
            "manager_id": "TEST_nonexistent",
            "requested_limit": float(b["limit_usd"]) + 1000.0,
            "reason": "TEST_ bad manager",
        }
        r = client.post(f"{API}/budget-requests", json=payload, timeout=20)
        assert r.status_code == 404

    def test_list_requests_filters(self, client):
        for status in ("pending", "approved", "rejected"):
            r = client.get(f"{API}/budget-requests", params={"status": status}, timeout=20)
            assert r.status_code == 200
            rows = r.json()
            assert isinstance(rows, list)
            for row in rows:
                assert row["status"] == status

    def test_approve_updates_budget(self, client):
        # Create a fresh request
        budgets = client.get(f"{API}/budgets", timeout=20).json()
        b = budgets[1]
        new_limit = float(b["limit_usd"]) + 7777.0
        r = client.post(
            f"{API}/budget-requests",
            json={
                "group_id": b["scope_id"],
                "manager_id": b["manager_id"],
                "requested_limit": new_limit,
                "reason": "TEST_ approve flow",
            },
            timeout=20,
        )
        assert r.status_code == 200
        req_id = r.json()["id"]
        # Approve
        rd = client.post(
            f"{API}/budget-requests/{req_id}/decision",
            json={"decision": "approved", "note": "TEST_ ok", "decided_by": "tester"},
            timeout=20,
        )
        assert rd.status_code == 200, rd.text
        assert rd.json()["status"] == "approved"
        # Budget limit updated
        b2 = next(x for x in client.get(f"{API}/budgets").json() if x["id"] == b["id"])
        assert abs(float(b2["limit_usd"]) - new_limit) < 0.01
        # Already-decided → 400
        r2 = client.post(
            f"{API}/budget-requests/{req_id}/decision",
            json={"decision": "approved"},
            timeout=20,
        )
        assert r2.status_code == 400

    def test_reject_does_not_change_budget(self, client):
        budgets = client.get(f"{API}/budgets", timeout=20).json()
        b = budgets[2]
        orig_limit = float(b["limit_usd"])
        r = client.post(
            f"{API}/budget-requests",
            json={
                "group_id": b["scope_id"],
                "manager_id": b["manager_id"],
                "requested_limit": orig_limit + 4444.0,
                "reason": "TEST_ reject flow",
            },
            timeout=20,
        )
        req_id = r.json()["id"]
        rd = client.post(
            f"{API}/budget-requests/{req_id}/decision",
            json={"decision": "rejected"},
            timeout=20,
        )
        assert rd.status_code == 200
        b2 = next(x for x in client.get(f"{API}/budgets").json() if x["id"] == b["id"])
        assert abs(float(b2["limit_usd"]) - orig_limit) < 0.01


# --- Realtime (iteration 2) ------------------------------------------------
class TestRealtime:
    def test_live_snapshot(self, client):
        r = client.get(f"{API}/realtime/live", params={"minutes": 10}, timeout=20)
        assert r.status_code == 200
        d = r.json()
        for k in ("tokens", "cost_usd", "events", "otel_events", "active_users", "as_of", "window_minutes"):
            assert k in d
        assert d["window_minutes"] == 10
        # as_of looks like ISO timestamp
        assert "T" in d["as_of"]

    def test_live_users(self, client):
        r = client.get(f"{API}/realtime/live-users", params={"minutes": 60, "limit": 5}, timeout=20)
        assert r.status_code == 200
        rows = r.json()
        assert isinstance(rows, list)
        if rows:
            for k in ("user_id", "name", "email", "tokens", "spent_usd", "last_seen"):
                assert k in rows[0]

    def test_live_feed(self, client):
        r = client.get(f"{API}/realtime/feed", params={"limit": 10}, timeout=20)
        assert r.status_code == 200
        rows = r.json()
        assert isinstance(rows, list) and len(rows) > 0
        for k in ("user_name", "group_name", "source", "total_tokens"):
            assert k in rows[0]

    def test_simulator_toggle_and_otel_events(self, client):
        import time
        # Ensure simulator is enabled
        r = client.post(f"{API}/realtime/simulator", params={"enabled": "true"}, timeout=20)
        assert r.status_code == 200 and r.json()["enabled"] is True
        # Disable
        r = client.post(f"{API}/realtime/simulator", params={"enabled": "false"}, timeout=20)
        assert r.status_code == 200 and r.json()["enabled"] is False
        s = client.get(f"{API}/realtime/simulator", timeout=15).json()
        assert s["enabled"] is False
        # Re-enable and wait for OTEL events to appear in feed
        client.post(f"{API}/realtime/simulator", params={"enabled": "true"}, timeout=20)
        time.sleep(12)
        feed = client.get(f"{API}/realtime/feed", params={"limit": 12}, timeout=20).json()
        # At least one recent OTEL event should be present
        assert any(row.get("source") == "OTEL" for row in feed)


# --- Iteration 3: Anthropic Admin integration & CSV exports ---------------
class TestAnthropicAdmin:
    def test_key_status_unconfigured(self, client):
        # Ensure clean state
        client.delete(f"{API}/anthropic/key", timeout=20)
        r = client.get(f"{API}/anthropic/key/status", timeout=20)
        assert r.status_code == 200
        assert r.json() == {"configured": False}

    def test_save_key_bad_prefix(self, client):
        r = client.post(f"{API}/anthropic/key", json={"admin_key": "sk-bad-key"}, timeout=20)
        assert r.status_code == 400
        assert "sk-ant-admin" in r.json().get("detail", "")
        # Still unconfigured
        s = client.get(f"{API}/anthropic/key/status", timeout=20)
        assert s.json() == {"configured": False}

    def test_save_key_bogus_admin_prefix(self, client):
        # Real validation path against Anthropic — should not be 200
        r = client.post(
            f"{API}/anthropic/key",
            json={"admin_key": "sk-ant-admin-this-is-not-a-real-key-xxxxxxxxx"},
            timeout=45,
        )
        assert r.status_code != 200
        assert r.status_code in (400, 401, 403, 502, 504)
        # Not persisted
        s = client.get(f"{API}/anthropic/key/status", timeout=20)
        assert s.json() == {"configured": False}

    def test_delete_key_noop_safe(self, client):
        r = client.delete(f"{API}/anthropic/key", timeout=20)
        assert r.status_code == 200
        assert r.json() == {"configured": False}

    def test_sync_without_key(self, client):
        client.delete(f"{API}/anthropic/key", timeout=20)
        r = client.post(
            f"{API}/anthropic/sync",
            json={"start_date": "2025-01-01", "end_date": "2025-01-02"},
            timeout=20,
        )
        assert r.status_code == 400
        assert "No Admin key" in r.json().get("detail", "")

    def test_sync_history_array(self, client):
        r = client.get(f"{API}/anthropic/syncs", timeout=20)
        assert r.status_code == 200
        assert isinstance(r.json(), list)

    def test_summary_shape(self, client):
        r = client.get(f"{API}/anthropic/summary", params={"days": 30}, timeout=20)
        assert r.status_code == 200
        d = r.json()
        for k in (
            "window_days", "total_tokens", "total_cost_usd",
            "workspaces", "models", "by_workspace", "by_model", "last_sync",
        ):
            assert k in d
        assert d["window_days"] == 30
        assert isinstance(d["workspaces"], list)
        assert isinstance(d["models"], list)
        assert isinstance(d["by_workspace"], list)
        assert isinstance(d["by_model"], list)


# --- CSV exports ----------------------------------------------------------
class TestCSVExports:
    @pytest.mark.parametrize("dim", ["user", "department", "group", "manager"])
    def test_utilization_csv(self, client, dim):
        r = client.get(
            f"{API}/export/utilization.csv",
            params={"dimension": dim, "days": 7},
            timeout=30,
        )
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/csv")
        body = r.text
        lines = [ln for ln in body.splitlines() if ln.strip()]
        assert len(lines) >= 2, f"expected header+data, got {len(lines)} lines"
        header = lines[0]
        for col in ("dimension", "name", "email", "tokens"):
            assert col in header

    def test_budgets_csv(self, client):
        r = client.get(f"{API}/export/budgets.csv", timeout=20)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/csv")
        lines = [ln for ln in r.text.splitlines() if ln.strip()]
        # 1 header + 9 group budgets
        assert len(lines) == 10, f"expected 1 header + 9 rows, got {len(lines)}"

    def test_events_csv(self, client):
        r = client.get(f"{API}/export/events.csv", params={"limit": 50}, timeout=30)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/csv")
        lines = [ln for ln in r.text.splitlines() if ln.strip()]
        assert len(lines) >= 2
        header = lines[0]
        for col in ("timestamp", "source", "model", "total_tokens", "cost_usd"):
            assert col in header


# --- Iteration 4: OTEL target proxy (split architecture) -----------------
class TestOtelProxyArchitecture:
    """Verify /api/otel-receiver/* proxies to the dedicated :8002 service
    and the legacy /api/ingest/otel still works as a thin proxy alias."""

    def test_proxy_healthz(self, client):
        r = client.get(f"{API}/otel-receiver/healthz", timeout=15)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d.get("status") == "ok"
        assert d.get("mongo") == "up"

    def test_proxy_root_metadata(self, client):
        r = client.get(f"{API}/otel-receiver/", timeout=15)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d.get("service") == "otel-target"
        assert "expected_metrics" in d
        assert "claude_code.token.usage" in d["expected_metrics"]
        assert "claude_code.cost.usage" in d["expected_metrics"]

    def test_proxy_ingest_writes_events(self, client, seeded_users):
        # Snapshot current OTEL event count
        r0 = client.get(f"{API}/events/recent", params={"limit": 200, "source": "OTEL"}, timeout=20)
        assert r0.status_code == 200
        before_ids = {row["id"] for row in r0.json()}

        email = seeded_users[2]["email"] if len(seeded_users) > 2 else seeded_users[0]["email"]
        session_id = f"TEST_proxy_{uuid.uuid4().hex[:8]}"
        payload = {
            "resource_attributes": {
                "user.email": email,
                "department": "Engineering",
                "service.name": "claude-code",
            },
            "metrics": [
                {"metric_name": "claude_code.token.usage", "value": 4321,
                 "attributes": {"type": "input", "model": "claude-sonnet-4-5", "session.id": session_id}},
                {"metric_name": "claude_code.token.usage", "value": 765,
                 "attributes": {"type": "output", "model": "claude-sonnet-4-5", "session.id": session_id}},
                {"metric_name": "claude_code.cost.usage", "value": 0.12,
                 "attributes": {"model": "claude-sonnet-4-5", "session.id": session_id}},
            ],
        }
        r = client.post(f"{API}/otel-receiver/v1/ingest", json=payload, timeout=20)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d.get("receiver") == "otel-target:8002"
        assert d.get("events_written", 0) >= 1
        assert d.get("accepted_metrics", 0) == 3

        # Verify event is persisted in Mongo via /api/events/recent
        r2 = client.get(f"{API}/events/recent", params={"limit": 200, "source": "OTEL"}, timeout=20)
        assert r2.status_code == 200
        rows = r2.json()
        matching = [row for row in rows if row.get("session_id") == session_id]
        assert matching, "new OTEL event with our session_id not found in /api/events/recent"
        new_ids = {row["id"] for row in rows} - before_ids
        assert new_ids, "expected at least one new event id after proxy ingest"

    def test_proxy_ingest_skips_unknown_email(self, client):
        payload = {
            "resource_attributes": {"user.email": f"TEST_unknown_{uuid.uuid4().hex[:6]}@nowhere.dev"},
            "metrics": [
                {"metric_name": "claude_code.token.usage", "value": 50,
                 "attributes": {"type": "input", "model": "claude-sonnet-4-5"}}
            ],
        }
        r = client.post(f"{API}/otel-receiver/v1/ingest", json=payload, timeout=20)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d.get("receiver") == "otel-target:8002"
        assert d.get("skipped", 0) >= 1
        assert d.get("events_written", 0) == 0

    def test_legacy_ingest_otel_proxies_to_target(self, client, seeded_users):
        """Backwards compatibility: /api/ingest/otel still works and now
        carries the receiver='otel-target:8002' marker proving the proxy
        forwarded to the dedicated service."""
        email = seeded_users[0]["email"]
        session_id = f"TEST_legacy_{uuid.uuid4().hex[:8]}"
        payload = {
            "resource_attributes": {"user.email": email, "department": "Engineering"},
            "metrics": [
                {"metric_name": "claude_code.token.usage", "value": 222,
                 "attributes": {"type": "input", "model": "claude-sonnet-4-5", "session.id": session_id}},
            ],
        }
        r = client.post(f"{API}/ingest/otel", json=payload, timeout=20)
        assert r.status_code == 200, r.text
        d = r.json()
        assert d.get("receiver") == "otel-target:8002", (
            f"legacy endpoint did not proxy to dedicated target: {d}"
        )
        assert d.get("events_written", 0) >= 1
