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
