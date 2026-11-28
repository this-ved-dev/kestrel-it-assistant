"""ConversationDirectory contract: a conversation is bound to one employee, once, for good.

The Conversation API binds a conversation when it starts (brief section 4.6, layer 1). Tools
are scoped by conversation ID and resolve the employee through this binding, so nothing the
model says can point a tool at someone else's records (brief section 4.4).
"""

import pytest

from kestrel.domain.conversations import ConversationBindingError
from kestrel.ports.records import ConversationDirectory


def test_an_unbound_conversation_has_no_employee(conversations: ConversationDirectory) -> None:
    assert conversations.employee_of("conv-unknown") is None


def test_a_bound_conversation_resolves_to_its_employee(
    conversations: ConversationDirectory,
) -> None:
    conversations.bind("conv-1", "KES-1001")

    assert conversations.employee_of("conv-1") == "KES-1001"


def test_binding_again_to_the_same_employee_is_a_no_op(
    conversations: ConversationDirectory,
) -> None:
    conversations.bind("conv-1", "KES-1001")
    conversations.bind("conv-1", "KES-1001")

    assert conversations.employee_of("conv-1") == "KES-1001"


def test_a_conversation_cannot_be_rebound_to_someone_else(
    conversations: ConversationDirectory,
) -> None:
    conversations.bind("conv-1", "KES-1001")

    with pytest.raises(ConversationBindingError, match="conv-1"):
        conversations.bind("conv-1", "KES-1020")

    assert conversations.employee_of("conv-1") == "KES-1001"


def test_conversations_are_independent(conversations: ConversationDirectory) -> None:
    conversations.bind("conv-1", "KES-1001")
    conversations.bind("conv-2", "KES-1020")

    assert conversations.employee_of("conv-1") == "KES-1001"
    assert conversations.employee_of("conv-2") == "KES-1020"


@pytest.mark.parametrize("bad", ["", "   "])
def test_blank_ids_are_refused(conversations: ConversationDirectory, bad: str) -> None:
    with pytest.raises(ValueError):
        conversations.bind(bad, "KES-1001")
    with pytest.raises(ValueError):
        conversations.bind("conv-1", bad)
