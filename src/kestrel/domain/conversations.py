"""Conversation bindings: each conversation belongs to exactly one employee, for good.

The Conversation API binds a conversation when it starts (brief section 4.6, layer 1).
Tools are scoped by conversation or request ID and resolve the employee through this
binding, never from anything the model or the UI says later (brief section 4.4).
"""

from __future__ import annotations


class ConversationBindingError(ValueError):
    """The conversation is already bound to a different employee."""


def check_binding(conversation_id: str, employee_id: str) -> None:
    """Refuse blank IDs before anything is stored.

    Raises:
        ValueError: If either ID is blank.
    """
    if not conversation_id.strip():
        raise ValueError("conversation_id must not be blank")
    if not employee_id.strip():
        raise ValueError("employee_id must not be blank")


def rebinding_error(conversation_id: str) -> ConversationBindingError:
    """The error for an attempt to move a conversation to another employee.

    The message names the conversation only, never either employee.
    """
    return ConversationBindingError(
        f"conversation {conversation_id} is already bound to another employee"
    )
