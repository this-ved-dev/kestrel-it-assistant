"""The decision ledger's hash chain (brief section 4.7, plan Audit): pure, no storage.

Each entry's hash covers its sequence number, the previous entry's hash and every field,
so changing, removing or reordering any row breaks verification from that row on.
"""

from __future__ import annotations

from dataclasses import fields, replace
from datetime import UTC, datetime

import pytest

from kestrel.domain.ledger import (
    GENESIS_HASH,
    LedgerDraft,
    LedgerEntry,
    canonical,
    seal,
    verify_chain,
)

AT = datetime(2026, 11, 27, 9, 0, tzinfo=UTC)


def draft(number: str = "REQ-000001", **overrides: object) -> LedgerDraft:
    base = LedgerDraft(
        event="decision",
        request_number=number,
        trace_id="0" * 31 + "1",
        recorded_at=AT,
        actor="kestrel-agent",
        pipeline="rules_first",
        strategy="rules-first",
        proposed="approve",
        final="approve",
        status="approved",
        clauses=("EQ-3.1", "EQ-5.1"),
        reasons=(),
        rules_fired=(),
        override_reason=None,
        prompt_versions=(),
        run_cost_usd=0.0,
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def chain(*drafts: LedgerDraft) -> list[LedgerEntry]:
    entries: list[LedgerEntry] = []
    for d in drafts:
        prev = entries[-1].row_hash if entries else GENESIS_HASH
        entries.append(seal(d, seq=len(entries) + 1, prev_hash=prev))
    return entries


def test_a_clean_chain_verifies() -> None:
    entries = chain(draft(), draft("REQ-000002"), draft("REQ-000003", final="deny"))

    assert verify_chain(entries) == ()
    assert entries[0].prev_hash == GENESIS_HASH
    assert entries[1].prev_hash == entries[0].row_hash
    assert len(entries[2].row_hash) == 64


def test_an_empty_ledger_verifies() -> None:
    assert verify_chain([]) == ()


@pytest.mark.parametrize("name", [f.name for f in fields(LedgerDraft)])
def test_the_hash_covers_every_field(name: str) -> None:
    entries = chain(draft(), draft("REQ-000002"))
    original = getattr(entries[1].draft, name)
    changed = {
        str: lambda v: v + "x",
        tuple: lambda v: (*v, "EQ-9.9"),
        float: lambda v: v + 0.01,
        datetime: lambda v: v.replace(minute=1),
        type(None): lambda v: "now set",
    }[type(original)](original)
    if name == "event":
        changed = "signoff"  # another valid kind; validation would refuse a made-up one
    tampered = replace(entries[1], draft=replace(entries[1].draft, **{name: changed}))

    problems = verify_chain([entries[0], tampered])

    assert [(p.seq, p.kind) for p in problems] == [(2, "hash_mismatch")]


def test_a_removed_row_is_found() -> None:
    entries = chain(draft(), draft("REQ-000002"), draft("REQ-000003"))

    kinds = {p.kind for p in verify_chain([entries[0], entries[2]])}

    assert {"seq_gap", "broken_link"} <= kinds


def test_reordered_rows_are_found() -> None:
    entries = chain(draft(), draft("REQ-000002"), draft("REQ-000003"))

    assert verify_chain([entries[0], entries[2], entries[1]])


def test_a_rehashed_forgery_still_breaks_the_next_link() -> None:
    """Recomputing the tampered row's own hash doesn't help: the next row points at the old one."""
    entries = chain(draft(), draft("REQ-000002"), draft("REQ-000003"))
    forged = seal(replace(entries[1].draft, final="deny"), seq=2, prev_hash=entries[0].row_hash)

    problems = verify_chain([entries[0], forged, entries[2]])

    assert [(p.seq, p.kind) for p in problems] == [(3, "broken_link")]


def test_the_first_row_must_start_from_genesis() -> None:
    (entry,) = chain(draft())

    assert [p.kind for p in verify_chain([replace(entry, prev_hash="f" * 64)])] == [
        "broken_link",
        "hash_mismatch",
    ]


def test_canonical_form_is_stable_and_timezone_explicit() -> None:
    text = canonical(draft())

    assert text == canonical(draft())
    assert '"recorded_at":"2026-11-27T09:00:00+00:00"' in text
    assert '"clauses":["EQ-3.1","EQ-5.1"]' in text


def test_naive_timestamps_are_refused() -> None:
    with pytest.raises(ValueError):
        draft(recorded_at=datetime(2026, 11, 27, 9, 0))


def test_the_event_kind_is_checked() -> None:
    with pytest.raises(ValueError):
        draft(event="edit")
