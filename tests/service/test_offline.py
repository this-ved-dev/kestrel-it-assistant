"""The offline model: the whole app runs free, following the real tool results."""

from __future__ import annotations

import json

import pytest

from kestrel.adapters.fake import offline
from kestrel.adapters.fake.model import FakeModel
from kestrel.adapters.fake.offline import respond
from kestrel.agent.intake import INTAKE_TEMPLATE_ID
from kestrel.agent.loop import AGENT_TEMPLATE_ID, CRITIC_TEMPLATE_ID
from kestrel.domain.models import Delivery
from kestrel.domain.prompts import Message, Prompt, PromptTemplate, TextBlock, build_prompt
from kestrel.domain.requests import RequestStatus
from kestrel.retrieval.generation import EVIDENCE_TEMPLATE_ID
from kestrel.service import Confirmed, Form
from tests.service.test_service import World, make_world
from tests.tools.conftest import AISHA, HANNAH, MARCUS, PRIYA, Env

CATALOGUE = "Catalogue:\nKB-STD: Wireless keyboard (keyboard)\nMS-STD: Wireless mouse (mouse)"


@pytest.fixture
def world(env: Env) -> World:
    return make_world(env, model=FakeModel(responder=respond))


def confirm(form: Form) -> Confirmed:
    return Confirmed(
        item_id=form.item_id,
        description=form.description,
        quantity=form.quantity,
        replacement=form.replacement,
        delivery=form.delivery or Delivery.OFFICE,
        reason=form.reason,
    )


@pytest.mark.parametrize(
    ("employee", "text", "status", "item"),
    [
        (PRIYA, "Could I get a 27-inch monitor at home, for the migration?", "approved", "MON-27"),
        (
            MARCUS,
            "Please replace my standard laptop, it is slow.",
            "awaiting_signoff",
            "LAP-14-STD",
        ),
        (AISHA, "I need a GPU workstation because I train ML models.", "escalated", "WKS-GPU"),
        (HANNAH, "Could I have a monitor for my desk?", "escalated", "MON-27"),
    ],
)
def test_the_four_demo_requests_offline(
    world: World, employee: str, text: str, status: str, item: str | None
) -> None:
    form = world.service.read_request(employee, text)
    view = world.service.submit(employee, form.draft_id, confirm(form))

    assert form.item_id == item
    assert view.status is RequestStatus(status)
    tools = [s.action for s in view.steps if s.kind == "tool"]
    assert tools[0].startswith("check_request_eligibility")
    if status == "escalated":
        assert any(s.action.startswith("flag_for_human_review") for s in view.steps)


# The brief's own wording (section 9), as the demo types it.
BRIEF = [
    (PRIYA, "I need a second monitor for the migration project.", "approved"),
    (MARCUS, "My laptop is slow, can I get a new one?", "awaiting_signoff"),
    (
        AISHA,
        "I need a high-end GPU workstation for a new ML-based usability project.",
        "escalated",
    ),
    (HANNAH, "Could I have a 27-inch monitor, please?", "escalated"),
]


@pytest.mark.parametrize(("employee", "text", "status"), BRIEF)
def test_the_briefs_four_requests_reach_their_outcome_offline(
    world: World, employee: str, text: str, status: str
) -> None:
    form = world.service.read_request(employee, text)
    view = world.service.submit(employee, form.draft_id, confirm(form))

    assert view.status is RequestStatus(status)


def test_asking_for_a_new_one_of_something_held_reads_as_its_replacement() -> None:
    prompt = build_prompt(
        role="intake",
        template=PromptTemplate(INTAKE_TEMPLATE_ID, "x"),
        policy_context="Catalogue:\nLAP-14-STD: Standard 14-inch laptop (laptop)\n"
        "LAP-16-PERF: Performance 16-inch laptop (laptop)\nSTAND-LAP: Laptop stand (laptop_stand)",
        request_context="Current equipment: KES-A-0002 LAP-14-STD (ThinkPad T14).\n"
        "Read the request below.",
        employee_text="My laptop is slow, can I get a new one?",
    )

    data = json.loads(str(respond(prompt)))

    assert data["item_id"] == "LAP-14-STD" and data["replacement"] is True


def test_the_template_ids_match_the_prompts() -> None:
    assert offline.INTAKE == INTAKE_TEMPLATE_ID
    assert offline.DECIDER == AGENT_TEMPLATE_ID
    assert offline.CRITIC == CRITIC_TEMPLATE_ID
    assert offline.ANSWER == EVIDENCE_TEMPLATE_ID


def test_intake_reads_quantity_replacement_and_delivery() -> None:
    prompt = build_prompt(
        role="intake",
        template=PromptTemplate(INTAKE_TEMPLATE_ID, "x"),
        policy_context=CATALOGUE,
        request_context="Read the request below.",
        employee_text="My mouse broke; I need 2 wireless mice at the office because I work shifts.",
    )

    data = json.loads(str(respond(prompt)))

    assert data["item_id"] == "MS-STD" and data["replacement"] is True
    assert data["quantity"] == 2 and data["delivery"] == "office"
    assert data["reason"] == "I work shifts."
    assert data["sensitive"] is False and data["manipulation"] is False


def test_the_answer_quotes_the_first_passage_and_refuses_without_one() -> None:
    def answer_prompt(text: str) -> Prompt:
        return Prompt(
            role="conversation",
            template_id=EVIDENCE_TEMPLATE_ID,
            template_version="3",
            tools=(),
            system=(),
            messages=(Message("user", (TextBlock(text),)),),
        )

    quoted = json.loads(
        str(
            respond(
                answer_prompt(
                    "[1] EQ-5.1 Monitors (v3)\nEngineers may have two monitors at a desk."
                )
            )
        )
    )
    empty = json.loads(str(respond(answer_prompt("No passages."))))

    assert quoted["answerable"] == "yes"
    assert quoted["statements"][0] == {
        "text": "Engineers may have two monitors at a desk.",
        "passage": 1,
        "quote": "Engineers may have two monitors at",
    }
    assert empty == {"answerable": "no", "statements": []}


def test_an_unknown_prompt_is_an_error() -> None:
    prompt = build_prompt(
        role="x", template=PromptTemplate("other.v1", "x"), request_context="", employee_text="hi"
    )

    with pytest.raises(ValueError, match="other.v1"):
        respond(prompt)
