"""record_review: a reviewer signs off a denial or decides an escalation (brief section 4.5).

The reviewer is the token's subject, never an argument, so the agent can't act as one.
The server checks the subject is an active reviewer and not the requester.
"""

from __future__ import annotations

from typing import Any

import pytest

from kestrel.domain.requests import RequestStatus
from kestrel.mcp_server.auth import READ_ROLE, REVIEW_ROLE, WRITE_ROLE

from .conftest import Running, text

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
BOTH = (READ_ROLE, WRITE_ROLE)
DANA, TOM = "KES-1004", "KES-1005"


def ok(result: Any) -> dict[str, Any]:
    assert not result.is_error, text(result)
    return result.structured_content  # type: ignore[no-any-return]


def error(result: Any) -> str:
    assert result.is_error, result.structured_content
    return text(result)


def decided(mcp: Running, key: str, outcome: str, *, conversation: str | None = None) -> str:
    """A fresh request with the given decision written back."""
    created = ok(
        mcp.call(
            "create_equipment_request",
            {
                "conversation_id": conversation or mcp.demo.priya,
                "summary": "Laptop refresh",
                "idempotency_key": key,
                "request_type": "replacement_refresh",
                "lines": [{"item_id": "LAP-14-STD", "quantity": 1, "replacement": True}],
                "delivery": "home",
            },
            roles=BOTH,
        )
    )
    number = str(created["request_number"])
    if outcome == "received":
        return number
    ok(mcp.call("mark_checking_policy", {"request_number": number}, roles=BOTH))
    reasons = ["off_catalogue"] if outcome == "escalate" else []
    ok(
        mcp.call(
            "record_decision",
            {
                "request_number": number,
                "outcome": outcome,
                "clauses": ["EQ-4.1"],
                "reasons": reasons,
                "pipeline": "rules_first",
                "strategy": "rules-first",
                "explanation": "Test decision.",
            },
            roles=BOTH,
        )
    )
    return number


def review(
    mcp: Running,
    number: str,
    action: str,
    *,
    subject: str = DANA,
    roles: tuple[str, ...] = (REVIEW_ROLE,),
) -> Any:
    return mcp.call(
        "record_review",
        {"request_number": number, "action": action, "note": "Checked the asset record."},
        roles=roles,
        subject=subject,
    )


class TestSignOff:
    def test_a_reviewer_signs_off_a_denial(self, mcp: Running) -> None:
        number = decided(mcp, "rv-signoff", "deny")

        detail = ok(review(mcp, number, "sign_off"))

        assert detail["status"] == RequestStatus.DENIED.value
        assert detail["decision"]["outcome"] == "deny"
        assert detail["decision"]["clauses"] == ["EQ-4.1"]
        record = mcp.container.ticketing.get(number)
        assert record is not None and record.decision is not None
        assert (record.decision.pipeline, record.decision.strategy) == ("review", "sign_off")
        assert record.work_notes[-1].author == DANA
        assert "sign_off" in record.work_notes[-1].text

    def test_signing_off_twice_changes_nothing(self, mcp: Running) -> None:
        number = decided(mcp, "rv-twice", "deny")
        ok(review(mcp, number, "sign_off"))
        notes = len(mcp.container.ticketing.get(number).work_notes)  # type: ignore[union-attr]

        again = ok(review(mcp, number, "sign_off"))

        assert again["status"] == "denied"
        assert len(mcp.container.ticketing.get(number).work_notes) == notes  # type: ignore[union-attr]

    def test_a_reviewer_can_overturn_a_denial(self, mcp: Running) -> None:
        number = decided(mcp, "rv-overturn", "deny")

        detail = ok(review(mcp, number, "approve", subject=TOM))

        assert detail["status"] == "approved" and detail["decision"]["outcome"] == "approve"


class TestEscalations:
    @pytest.mark.parametrize(("action", "status"), [("approve", "approved"), ("deny", "denied")])
    def test_a_reviewer_decides(self, mcp: Running, action: str, status: str) -> None:
        number = decided(mcp, f"rv-esc-{action}", "escalate")

        detail = ok(review(mcp, number, action))

        assert detail["status"] == status and detail["decision"]["reasons"] == []

    def test_an_escalation_is_not_signed_off(self, mcp: Running) -> None:
        number = decided(mcp, "rv-esc-signoff", "escalate")

        assert "[invalid_argument]" in error(review(mcp, number, "sign_off"))


class TestRefusals:
    def test_an_undecided_request(self, mcp: Running) -> None:
        number = decided(mcp, "rv-undecided", "received")

        assert "[conflict]" in error(review(mcp, number, "approve"))

    def test_an_approved_request(self, mcp: Running) -> None:
        number = decided(mcp, "rv-approved", "approve")

        assert "[conflict]" in error(review(mcp, number, "deny"))

    @pytest.mark.parametrize("subject", ["KES-1001", "kestrel-agent", "KES-9999"])
    def test_only_reviewers_review(self, mcp: Running, subject: str) -> None:
        number = decided(mcp, f"rv-who-{subject}", "deny")

        message = error(review(mcp, number, "sign_off", subject=subject))

        assert "[forbidden]" in message and "reviewer" in message
        assert mcp.container.ticketing.get(number).status is RequestStatus.AWAITING_SIGNOFF  # type: ignore[union-attr]

    def test_nobody_reviews_their_own_request(self, mcp: Running) -> None:
        mcp.container.conversations.bind("conv-dana", DANA)
        number = decided(mcp, "rv-own", "deny", conversation="conv-dana")

        assert "[forbidden]" in error(review(mcp, number, "sign_off", subject=DANA))
        assert ok(review(mcp, number, "sign_off", subject=TOM))["status"] == "denied"

    def test_it_needs_the_review_role(self, mcp: Running) -> None:
        number = decided(mcp, "rv-role", "deny")

        message = error(review(mcp, number, "sign_off", roles=BOTH))

        assert "[forbidden]" in message and REVIEW_ROLE in message

    def test_an_unknown_action(self, mcp: Running) -> None:
        number = decided(mcp, "rv-action", "deny")

        assert review(mcp, number, "teleport").is_error
