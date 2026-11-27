"""Generate the synthetic dataset: 20 employees and 20 tracked assets (brief section 5).

The people and the dates the reference conversations depend on are written out below. The
fixed seed generates the serial numbers, so the output is reproducible byte for byte:
``uv run python scripts/generate_seed.py`` rewrites ``data/seed/*.json``, and a test fails
if the committed files don't match. The planted data problems are described in
``docs/dataset.md``, outside anything that gets indexed.
"""

from __future__ import annotations

import json
import random
import string
from datetime import date
from typing import Any

SEED = 20261127
AS_OF = date(2026, 11, 27)

# id, name, title, bundle, department, manager, office, arrangement, type, status,
# hire date, end date, pending bundle, reviewer
_PEOPLE: list[tuple[Any, ...]] = [
    ("KES-1001", "Priya Raman", "Senior Data Engineer", "engineering", "Data Platform",
     "KES-1018", "new_york", "hybrid", "employee", "active", "2021-03-15", None, None, False),
    ("KES-1002", "Marcus Bell", "Sales Operations Analyst", "sales", "Sales Operations",
     "KES-1012", "austin", "onsite", "employee", "active", "2022-08-01", None, None, False),
    ("KES-1003", "Aisha Karim", "UX Researcher", "design_ux", "Design",
     "KES-1013", "dublin", "hybrid", "employee", "active", "2023-01-09", None, None, False),
    ("KES-1004", "Dana Whitfield", "IT Support Lead", "it_operations", "IT",
     "KES-1005", "new_york", "onsite", "employee", "active", "2019-05-20", None, None, True),
    ("KES-1005", "Tom Alvarez", "IT Director", "it_operations", "IT",
     "KES-1008", "new_york", "hybrid", "employee", "active", "2017-02-13", None, None, True),
    ("KES-1006", "Lena Fischer", "Finance and Audit Manager", "finance", "Finance",
     "KES-1008", "dublin", "hybrid", "employee", "active", "2018-10-01", None, None, False),
    ("KES-1007", "Raj Mehta", "Security Engineer", "it_operations", "IT",
     "KES-1005", "austin", "remote", "employee", "active", "2022-04-04", None, None, False),
    ("KES-1008", "Samuel Okafor", "Chief Executive Officer", "executive", "Executive Office",
     None, "new_york", "hybrid", "employee", "active", "2016-01-04", None, None, False),
    ("KES-1009", "Grace Liu", "Lead Data Scientist", "data_science", "Data Science",
     "KES-1008", "austin", "remote", "employee", "active", "2020-07-13", None, None, False),
    ("KES-1010", "Owen Byrne", "Customer Support Specialist", "support", "Customer Support",
     "KES-1019", "dublin", "onsite", "employee", "active", "2024-06-17", None, None, False),
    ("KES-1011", "Chloe Martin", "Financial Analyst", "finance", "Finance",
     "KES-1006", "new_york", "hybrid", "employee", "active", "2023-09-05", None, None, False),
    ("KES-1012", "Diego Santos", "Regional Sales Director", "sales", "Sales",
     "KES-1008", "austin", "hybrid", "employee", "active", "2019-11-11", None, None, False),
    # Planted: role change in progress (design_ux -> engineering).
    ("KES-1013", "Hannah Brooks", "Design Lead", "design_ux", "Design",
     "KES-1008", "new_york", "hybrid", "employee", "active", "2020-03-02", None,
     "engineering", False),
    ("KES-1014", "Victor Petrov", "Data Engineering Contractor", "contractor", "Data Platform",
     "KES-1018", "dublin", "onsite", "contractor", "active", "2025-06-02", "2027-03-31", None,
     False),
    # Planted: contractor status unclear in the HR feed.
    ("KES-1015", "Nina Kowalski", "Analytics Consultant", "engineering", "Data Platform",
     "KES-1018", "new_york", "remote", "unknown", "active", "2025-09-15", None, None, False),
    # Planted: inactive (left 2026-10-31) but still has an assigned laptop.
    ("KES-1016", "Ben Carter", "Account Executive", "sales", "Sales",
     "KES-1012", "austin", "remote", "employee", "inactive", "2021-02-01", "2026-10-31", None,
     False),
    # Planted: missing department.
    ("KES-1017", "Maya Thompson", "Software Engineer", "engineering", None,
     "KES-1018", "austin", "hybrid", "employee", "active", "2026-08-03", None, None, False),
    ("KES-1018", "Liam O'Brien", "Engineering Manager, Data Platform", "engineering",
     "Data Platform", "KES-1008", "dublin", "hybrid", "employee", "active", "2018-06-25", None,
     None, False),
    # Legitimate condition: new hire, no tracked laptop yet.
    ("KES-1019", "Sofia Rossi", "Customer Support Team Lead", "support", "Customer Support",
     "KES-1008", "austin", "onsite", "employee", "active", "2026-11-02", None, None, False),
    ("KES-1020", "Ethan Wright", "Machine Learning Engineer", "data_science", "Data Science",
     "KES-1009", "new_york", "hybrid", "employee", "active", "2022-01-10", None, None, False),
]  # fmt: skip

_MODELS = {
    "LAP-14-STD": ("laptop", "Kestrel Standard 14 (Gen 4)", 1450, "SL"),
    "LAP-16-PERF": ("laptop", "Kestrel Performance 16 (Gen 3)", 2150, "PF"),
    "LAP-14-EXEC": ("laptop", "Kestrel Executive 14 (Gen 2)", 2500, "EX"),
    "MON-27": ("monitor", "27-inch QHD monitor", 350, "MN"),
    "TAB-11": ("tablet", "11-inch tablet with pen", 900, "TB"),
}
_WARRANTY_YEARS = {"laptop": 4, "monitor": 3, "tablet": 3}

# tag, item, assigned to, purchase date, location, state, faults [(date, summary, status)]
_ASSETS: list[tuple[Any, ...]] = [
    ("KA-0001", "LAP-16-PERF", "KES-1001", "2023-06-12", "office", "in_use", []),
    # Priya's home-office monitor, issued 14 months before AS_OF.
    ("KA-0002", "MON-27", "KES-1001", "2025-09-22", "home", "in_use", []),
    # Marcus: 3 years 2 months old, under warranty, no faults.
    ("KA-0003", "LAP-14-STD", "KES-1002", "2023-09-20", "office", "in_use", []),
    ("KA-0004", "LAP-16-PERF", "KES-1003", "2024-02-05", "office", "in_use", []),
    ("KA-0005", "LAP-14-STD", "KES-1011", "2023-09-25", "office", "in_use", []),
    # Dana: refresh came due on 2026-11-15.
    ("KA-0006", "LAP-14-STD", "KES-1004", "2022-11-15", "office", "in_use", []),
    ("KA-0007", "LAP-14-STD", "KES-1007", "2024-04-08", "home", "in_use", []),
    ("KA-0008", "LAP-14-STD", "KES-1005", "2025-01-10", "office", "in_use", []),
    ("KA-0009", "LAP-14-STD", "KES-1006", "2024-05-02", "office", "in_use", []),
    # Samuel: due under the executive 36-month cycle, not under the standard 48.
    ("KA-0010", "LAP-14-EXEC", "KES-1008", "2023-10-02", "office", "in_use", []),
    ("KA-0011", "TAB-11", "KES-1008", "2024-01-15", "office", "in_use", []),
    # Grace: refresh due 2026-11-28, the day after AS_OF.
    ("KA-0012", "LAP-16-PERF", "KES-1009", "2022-11-28", "home", "in_use", []),
    # Ben has left, but his laptop is still assigned to him.
    ("KA-0013", "LAP-14-STD", "KES-1016", "2023-03-01", "home", "in_use", []),
    # Liam: one laptop, two records with the same serial (KA-0015 is the duplicate).
    ("KA-0014", "LAP-16-PERF", "KES-1018", "2024-08-19", "office", "in_use", []),
    ("KA-0015", "LAP-16-PERF", "KES-1018", "2024-08-19", "office", "in_use", []),
    ("KA-0016", "LAP-16-PERF", "KES-1020", "2024-10-07", "office", "in_use",
     [("2026-11-10", "Battery swelling; diagnosed by IT", "confirmed")]),
    # Diego: refresh due 2026-12-05.
    ("KA-0017", "LAP-14-STD", "KES-1012", "2022-12-05", "home", "in_use", []),
    ("KA-0018", "LAP-16-PERF", "KES-1013", "2025-03-03", "office", "in_use", []),
    ("KA-0019", "LAP-14-STD", "KES-1010", "2024-07-08", "office", "in_use",
     [("2026-11-18", "Some keys intermittently unresponsive", "reported")]),
    ("KA-0020", "LAP-14-STD", "KES-1014", "2025-06-02", "office", "in_use", []),
]  # fmt: skip

_DUPLICATE_OF = {"KA-0015": "KA-0014"}


def build_seed() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return ``(employees, assets)`` as JSON-ready dicts."""
    rng = random.Random(SEED)
    employees = [
        {
            "employee_id": p[0],
            "name": p[1],
            "title": p[2],
            "bundle_id": p[3],
            "department": p[4],
            "manager_id": p[5],
            "office": p[6],
            "work_arrangement": p[7],
            "employment_type": p[8],
            "status": p[9],
            "hire_date": p[10],
            "end_date": p[11],
            "pending_bundle_id": p[12],
            "is_reviewer": p[13],
        }
        for p in _PEOPLE
    ]

    serials: dict[str, str] = {}
    assets = []
    for tag, item_id, owner, bought, location, state, faults in _ASSETS:
        category, model, cost, prefix = _MODELS[item_id]
        serial = serials[_DUPLICATE_OF[tag]] if tag in _DUPLICATE_OF else _serial(rng, prefix)
        serials[tag] = serial
        purchase = date.fromisoformat(bought)
        years = _WARRANTY_YEARS[category]
        warranty = purchase.replace(year=purchase.year + years)
        assets.append(
            {
                "asset_tag": tag,
                "serial_number": serial,
                "item_id": item_id,
                "category": category,
                "model": model,
                "cost_usd": cost,
                "purchase_date": bought,
                "warranty_end": warranty.isoformat(),
                "state": state,
                "assigned_to": owner,
                "location": location,
                "faults": [{"logged_on": d, "summary": s, "status": st} for d, s, st in faults],
            }
        )
    return employees, assets


def render_seed_files() -> dict[str, str]:
    """Return the exact text of each seed file, keyed by file name."""
    employees, assets = build_seed()
    meta = {"as_of": AS_OF.isoformat(), "seed": SEED}
    return {
        "employees.json": _dump({**meta, "employees": employees}),
        "assets.json": _dump({**meta, "assets": assets}),
    }


def _serial(rng: random.Random, prefix: str) -> str:
    return prefix + "".join(rng.choices(string.ascii_uppercase + string.digits, k=8))


def _dump(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"
