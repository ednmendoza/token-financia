"""Seed demo organisational hierarchy and ~30 days of token-usage events."""

import random
import uuid
from datetime import datetime, timedelta, timezone

from pricing import compute_cost

MODELS = [
    "claude-opus-4-5",
    "claude-sonnet-4-5",
    "claude-haiku-4-5",
]

# Default monthly USD budget per group (seeded on first start)
GROUP_BUDGETS = {
    "Platform": 5000,
    "Web Apps": 3500,
    "Data Infra": 4000,
    "Growth": 2500,
    "Design Systems": 1500,
    "Onboarding": 1200,
    "Support Ops": 900,
    "Applied ML": 7000,
    "Evaluation": 4500,
}

DEPARTMENTS = [
    {
        "name": "Engineering",
        "groups": [
            {"name": "Platform", "manager": "Priya Raman"},
            {"name": "Web Apps", "manager": "Marcus Lee"},
            {"name": "Data Infra", "manager": "Sofia Alvarez"},
        ],
    },
    {
        "name": "Product",
        "groups": [
            {"name": "Growth", "manager": "Hiro Tanaka"},
            {"name": "Design Systems", "manager": "Avery Cole"},
        ],
    },
    {
        "name": "Customer Success",
        "groups": [
            {"name": "Onboarding", "manager": "Lena Park"},
            {"name": "Support Ops", "manager": "Diego Santos"},
        ],
    },
    {
        "name": "Research",
        "groups": [
            {"name": "Applied ML", "manager": "Noah Williams"},
            {"name": "Evaluation", "manager": "Ines Dubois"},
        ],
    },
]

FIRST_NAMES = [
    "Alex", "Jordan", "Sam", "Riley", "Casey", "Morgan", "Quinn", "Taylor",
    "Drew", "Sage", "River", "Phoenix", "Wren", "Kai", "Zara", "Lior",
    "Anya", "Theo", "Maya", "Beck", "Indi", "Ezra", "Ravi", "Mira",
    "Yusuf", "Eli", "Mei", "Dax", "Iris", "Otto",
]
LAST_NAMES = [
    "Chen", "Patel", "Singh", "Garcia", "Nakamura", "OBrien", "Khan", "Costa",
    "Volkov", "Andersen", "Ito", "Mendes", "Bauer", "Reyes", "Larsen", "Cohen",
]


def build_org():
    """Return (departments, groups, managers, users) all as flat dicts."""
    departments, groups, managers, users = [], [], [], []
    used_emails = set()

    for dept in DEPARTMENTS:
        dept_id = str(uuid.uuid4())
        departments.append({"id": dept_id, "name": dept["name"]})

        for grp in dept["groups"]:
            grp_id = str(uuid.uuid4())
            mgr_id = str(uuid.uuid4())
            groups.append(
                {"id": grp_id, "name": grp["name"], "department_id": dept_id, "manager_id": mgr_id}
            )
            mgr_first, mgr_last = grp["manager"].split(" ", 1)
            mgr_email = f"{mgr_first.lower()}.{mgr_last.lower().replace(' ', '')}@acme.dev"
            managers.append(
                {
                    "id": mgr_id,
                    "name": grp["manager"],
                    "email": mgr_email,
                    "group_id": grp_id,
                    "department_id": dept_id,
                }
            )

            n_users = random.randint(4, 7)
            for _ in range(n_users):
                first = random.choice(FIRST_NAMES)
                last = random.choice(LAST_NAMES)
                email = f"{first.lower()}.{last.lower()}@acme.dev"
                while email in used_emails:
                    email = f"{first.lower()}.{last.lower()}{random.randint(1, 99)}@acme.dev"
                used_emails.add(email)
                users.append(
                    {
                        "id": str(uuid.uuid4()),
                        "name": f"{first} {last}",
                        "email": email,
                        "manager_id": mgr_id,
                        "group_id": grp_id,
                        "department_id": dept_id,
                    }
                )

    return departments, groups, managers, users


def build_usage_events(users, days: int = 30):
    """Synthesise per-user daily token-usage records.

    Source is randomly tagged so the Ingestion page shows a mix of API + OTEL.
    """
    events = []
    now = datetime.now(timezone.utc)

    # Some users are power users, some are casual
    intensity = {u["id"]: random.choice([0.4, 1.0, 1.0, 1.8, 3.5]) for u in users}

    for day_offset in range(days):
        day = (now - timedelta(days=day_offset)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        # For "today" bucket, cap hours strictly below current hour so the
        # realtime stream stays at the head of the feed.
        if day_offset == 0:
            cap_hour = max(8, now.hour - 1)
        else:
            cap_hour = 19
        for u in users:
            # Not every user has activity every day
            if random.random() > 0.55:
                continue
            sessions = max(1, int(random.gauss(2.5, 1.2) * intensity[u["id"]]))
            for _ in range(sessions):
                model = random.choices(
                    MODELS,
                    weights=[1, 6, 3],  # Sonnet dominates
                    k=1,
                )[0]
                input_tokens = int(random.gauss(8000, 4000) * intensity[u["id"]])
                input_tokens = max(200, input_tokens)
                output_tokens = int(input_tokens * random.uniform(0.15, 0.55))
                cache_read = int(input_tokens * random.uniform(0.0, 0.4))
                cache_creation = int(input_tokens * random.uniform(0.0, 0.1))
                cost = compute_cost(
                    model, input_tokens, output_tokens, cache_read, cache_creation
                )
                ts = day + timedelta(
                    hours=random.randint(8, cap_hour),
                    minutes=random.randint(0, 59),
                )
                events.append(
                    {
                        "id": str(uuid.uuid4()),
                        "user_id": u["id"],
                        "manager_id": u["manager_id"],
                        "group_id": u["group_id"],
                        "department_id": u["department_id"],
                        "model": model,
                        "input_tokens": input_tokens,
                        "output_tokens": output_tokens,
                        "cache_read_tokens": cache_read,
                        "cache_creation_tokens": cache_creation,
                        "total_tokens": input_tokens
                        + output_tokens
                        + cache_read
                        + cache_creation,
                        "cost_usd": cost,
                        "source": random.choices(["OTEL", "API"], weights=[7, 3])[0],
                        "session_id": str(uuid.uuid4()),
                        "timestamp": ts.isoformat(),
                    }
                )
    return events


async def ensure_seed(db):
    """If the org collections are empty, seed them with demo data."""
    if await db.departments.count_documents({}) > 0:
        return False

    random.seed(7)  # reproducible demo
    departments, groups, managers, users = build_org()
    events = build_usage_events(users, days=30)

    await db.departments.insert_many(departments)
    await db.groups.insert_many(groups)
    await db.managers.insert_many(managers)
    await db.users.insert_many(users)
    if events:
        # chunk to avoid huge single inserts
        chunk = 500
        for i in range(0, len(events), chunk):
            await db.usage_events.insert_many(events[i : i + chunk])

    # Seed monthly budgets per group
    now = datetime.now(timezone.utc).isoformat()
    budgets = [
        {
            "id": str(uuid.uuid4()),
            "scope_type": "group",
            "scope_id": g["id"],
            "scope_name": g["name"],
            "department_id": g["department_id"],
            "period": "monthly",
            "limit_usd": float(GROUP_BUDGETS.get(g["name"], 2000)),
            "currency": "USD",
            "created_at": now,
            "updated_at": now,
        }
        for g in groups
    ]
    if budgets:
        await db.budgets.insert_many(budgets)
    return True
