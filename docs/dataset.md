# Synthetic dataset

This file sits outside `policy/` on purpose. It describes the planted problems, and that
description must never be indexed or retrieved.

- **Source:** `src/kestrel/data/seed.py`, with fixed seed `20261127`. The people and the
  dates the reference conversations depend on are written out in the generator. The seed
  generates serial numbers.
- **Files:** `data/seed/employees.json` and `data/seed/assets.json`. Regenerate them with
  `uv run python scripts/generate_seed.py`. `tests/unit/test_seed_dataset.py` fails if the
  committed files differ from the generator's output.
- **Reference date (`as_of`):** 2026-11-27. Ages and refresh dates are relative to it, and
  the golden set is labelled as of this date.

## Employees (20)

Every one of the 9 role bundles has at least one employee.

| ID | Name | Title | Bundle | Notes |
|---|---|---|---|---|
| KES-1001 | Priya Raman | Senior Data Engineer | engineering | Reference 2: one monitor at home, issued 14 months ago |
| KES-1002 | Marcus Bell | Sales Operations Analyst | sales | Reference 1 and 3: laptop 3 years 2 months old, under warranty, no faults |
| KES-1003 | Aisha Karim | UX Researcher | design_ux | Reference 4: no workstation in her bundle |
| KES-1004 | Dana Whitfield | IT Support Lead | it_operations | Reviewer; laptop refresh due since 2026-11-15 |
| KES-1005 | Tom Alvarez | IT Director | it_operations | Reviewer; policy owner |
| KES-1006 | Lena Fischer | Finance and Audit Manager | finance | Audit persona |
| KES-1007 | Raj Mehta | Security Engineer | it_operations | Security persona; fully remote |
| KES-1008 | Samuel Okafor | Chief Executive Officer | executive | Restricted policy; due under the 36-month executive cycle |
| KES-1009 | Grace Liu | Lead Data Scientist | data_science | Refresh due 2026-11-28, the day after `as_of` |
| KES-1010 | Owen Byrne | Customer Support Specialist | support | Fault reported but not confirmed |
| KES-1011 | Chloe Martin | Financial Analyst | finance | |
| KES-1012 | Diego Santos | Regional Sales Director | sales | Refresh due 2026-12-05 |
| KES-1013 | Hannah Brooks | Design Lead | design_ux | **Planted:** role change in progress (to engineering) |
| KES-1014 | Victor Petrov | Data Engineering Contractor | contractor | Clear contractor, engagement ends 2027-03-31 |
| KES-1015 | Nina Kowalski | Analytics Consultant | engineering | **Planted:** contractor status unclear (`employment_type: unknown`) |
| KES-1016 | Ben Carter | Account Executive | sales | **Planted:** inactive since 2026-10-31, laptop still assigned |
| KES-1017 | Maya Thompson | Software Engineer | engineering | **Planted:** missing department |
| KES-1018 | Liam O'Brien | Engineering Manager, Data Platform | engineering | **Planted:** duplicate laptop record |
| KES-1019 | Sofia Rossi | Customer Support Team Lead | support | New hire with no tracked laptop (a legitimate condition) |
| KES-1020 | Ethan Wright | Machine Learning Engineer | data_science | Confirmed fault: qualifies for early replacement |

## Assets (20 tracked records)

- 17 laptops, 1 monitor and 1 tablet are real devices.
- `KA-0015` duplicates `KA-0014` (same serial number). It counts toward the 20.
- Consumables (keyboards, mice, headsets, webcams, stands, chargers) have no records,
  because they aren't tracked (EQ-2.2). For a consumable, "no history" means nothing. For a
  laptop, it means no laptop is on record (EQ-4.3).

## Planted data problems (brief section 5)

| Problem | Where | Engine behaviour |
|---|---|---|
| Role change in progress | Hannah Brooks | Escalates: `role_change_in_progress` |
| Inactive user with assigned assets | Ben Carter, `KA-0013` | Escalates: `inactive_employee` |
| Unclear contractor status | Nina Kowalski | Escalates: `contractor_status_unclear` |
| Duplicate asset record | `KA-0014` and `KA-0015` (Liam) | Escalates laptop requests: `asset_record_conflict`. Monitor requests are unaffected |
| Missing department | Maya Thompson | Escalates: `incomplete_employee_record` |
| Untracked peripherals | All consumables | Approved within 2 per request, with no history check |
| No tracked laptop | Sofia (new hire); Nina and Maya too | Laptop requests escalate: `no_asset_record` |
| Superseded policy copy | `policy/equipment_standard_2023.md` | Quarantined at ingestion (ADR 0008) |
