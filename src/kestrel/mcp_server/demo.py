"""Demo data for the Inspector checks and manual runs, with memory records only.

Binds two conversations, Priya Raman's (KES-1001) and Ethan Wright's (KES-1020), and opens one
request each, so every tool has something real to return. The Conversation API does the
binding in the real app (M4).
"""

from __future__ import annotations

from dataclasses import dataclass

from kestrel.domain.models import Delivery, EquipmentRequest, RequestLine, RequestType
from kestrel.domain.requests import NewRequest
from kestrel.ports.records import ConversationDirectory, TicketingSystem

PRIYA = "KES-1001"
ETHAN = "KES-1020"


@dataclass(frozen=True)
class DemoIds:
    """The IDs the demo data created."""

    priya: str
    ethan: str
    priya_request: str
    ethan_request: str


def seed_demo(conversations: ConversationDirectory, ticketing: TicketingSystem) -> DemoIds:
    """Bind the two demo conversations and open one request for each. Safe to repeat."""
    priya, ethan = "conv-demo-kes1001", "conv-demo-kes1020"
    conversations.bind(priya, PRIYA)
    conversations.bind(ethan, ETHAN)
    monitor = ticketing.create(
        NewRequest(
            employee_id=PRIYA,
            conversation_id=priya,
            summary="Second monitor",
            idempotency_key="demo-kes1001-monitor",
            request_type=RequestType.IN_BUNDLE_REQUEST,
            request=EquipmentRequest(PRIYA, (RequestLine("MON-27"),), Delivery.HOME),
        )
    )
    dock = ticketing.create(
        NewRequest(
            employee_id=ETHAN,
            conversation_id=ethan,
            summary="USB-C dock",
            idempotency_key="demo-kes1020-dock",
            request_type=RequestType.IN_BUNDLE_REQUEST,
            request=EquipmentRequest(ETHAN, (RequestLine("DOCK-USBC"),), Delivery.OFFICE),
        )
    )
    return DemoIds(priya, ethan, monitor.request_number, dock.request_number)
