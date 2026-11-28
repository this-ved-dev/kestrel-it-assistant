"""The extractor turns the employee's words into a structured request for the Confirm card.

The model fills fields; the code checks them. Unknown catalogue IDs become off-catalogue
descriptions, so the engine (not the model) decides what they are.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from kestrel.adapters.fake.model import FakeModel, FakeReply
from kestrel.domain.cost import Prices
from kestrel.domain.llm import CallSettings, LLMUnavailableError
from kestrel.domain.models import Delivery
from kestrel.orchestration.extractor import EXTRACTION_SCHEMA, ExtractionError, Extractor
from kestrel.prompting import load_template
from tests.factories import entitlements

ROOT = Path(__file__).resolve().parents[2]
CALL = CallSettings(deployment="claude-haiku-4-5", effort=None, max_tokens=2048)
PRICES = Prices(input=1.0, output=5.0, cache_write=1.25, cache_read=0.1)


def body(**overrides: Any) -> FakeReply:
    data: dict[str, Any] = {
        "lines": [{"item_id": "MON-27", "quantity": 1, "replacement": False, "description": ""}],
        "justification": "For the migration project",
        "delivery": "home",
        "missing_fields": [],
    }
    data.update(overrides)
    return FakeReply(text=json.dumps(data))


@pytest.fixture
def model() -> FakeModel:
    return FakeModel()


@pytest.fixture
def extractor(model: FakeModel) -> Extractor:
    return Extractor(
        provider=model,
        call=CALL,
        prices=PRICES,
        template=load_template(ROOT / "prompts", "extractor.v3"),
        entitlements=entitlements(),
    )


def test_a_clear_request(extractor: Extractor, model: FakeModel) -> None:
    model.script("extractor", "extractor.v3", body())

    result = extractor.extract(
        ["I need a second monitor for the migration project."], visibility_class="standard"
    )

    assert [(ln.item_id, ln.quantity) for ln in result.extraction.lines] == [("MON-27", 1)]
    assert result.extraction.justification == "For the migration project"
    assert result.extraction.delivery is Delivery.HOME
    assert result.extraction.missing_fields == ()
    assert result.cost_usd > 0


def test_the_prompt_lists_only_the_catalogue_the_class_may_see(
    extractor: Extractor, model: FakeModel
) -> None:
    model.script("extractor", "extractor.v3", body())

    extractor.extract(["A monitor."], visibility_class="standard")

    prompt = model.calls[0].prompt
    catalogue = prompt.system[1].text
    assert "MON-27" in catalogue and "LAP-14-EXEC" not in catalogue
    assert prompt.system[1].cache and prompt.output_schema == EXTRACTION_SCHEMA


def test_an_unknown_item_id_becomes_an_off_catalogue_description(
    extractor: Extractor, model: FakeModel
) -> None:
    lines = [{"item_id": "GPU-9000", "quantity": 1, "replacement": False, "description": "GPU rig"}]
    model.script("extractor", "extractor.v3", body(lines=lines))

    result = extractor.extract(["A GPU rig."], visibility_class="standard")

    line = result.extraction.lines[0]
    assert line.item_id is None and "GPU rig" in line.description
    assert result.extraction.unknown_items == ("GPU-9000",)


def test_an_item_the_class_may_not_see_is_treated_as_unknown(
    extractor: Extractor, model: FakeModel
) -> None:
    lines = [{"item_id": "LAP-14-EXEC", "quantity": 1, "replacement": False, "description": ""}]
    model.script("extractor", "extractor.v3", body(lines=lines))

    result = extractor.extract(["The exec laptop."], visibility_class="standard")

    assert result.extraction.lines[0].item_id is None
    assert "LAP-14-EXEC" not in result.extraction.lines[0].description


def test_missing_fields_are_reported(extractor: Extractor, model: FakeModel) -> None:
    model.script(
        "extractor", "extractor.v3", body(lines=[], delivery=None, missing_fields=["item"])
    )

    result = extractor.extract(["I need better equipment."], visibility_class="standard")

    assert result.extraction.lines == () and result.extraction.missing_fields == ("item",)
    assert not result.extraction.complete


def test_no_delivery_is_a_missing_field(extractor: Extractor, model: FakeModel) -> None:
    model.script("extractor", "extractor.v3", body(delivery=None))

    result = extractor.extract(["A monitor."], visibility_class="standard")

    assert "delivery" in result.extraction.missing_fields


@pytest.mark.parametrize(
    "text",
    ["nope", json.dumps({"lines": [{"item_id": "MON-27", "quantity": 99}]}), "{}"],
)
def test_malformed_output_is_an_extraction_error(
    extractor: Extractor, model: FakeModel, text: str
) -> None:
    model.script("extractor", "extractor.v3", FakeReply(text=text))

    with pytest.raises(ExtractionError):
        extractor.extract(["A monitor."], visibility_class="standard")


def test_a_model_failure_is_an_extraction_error(extractor: Extractor, model: FakeModel) -> None:
    model.script("extractor", "extractor.v3", LLMUnavailableError("throttled"))

    with pytest.raises(ExtractionError):
        extractor.extract(["A monitor."], visibility_class="standard")


def test_v3_tells_the_model_to_replace_what_the_employee_already_has() -> None:
    """ADR 0035: the request context lists current equipment; v2 says how to use it."""
    text = load_template(ROOT / "prompts", "extractor.v3").text

    assert "Current equipment" in text
    assert "replacement" in text and "item_id" in text


def test_v3_replaces_the_item_they_hold_and_a_complaint_is_not_a_justification() -> None:
    """v3: a replacement keeps the held item's ID, and a complaint isn't a justification.

    ADR 0035, reference 3 live (2026-11-28): "My laptop is slow, can I get a new one?"
    became a replacement with LAP-16-PERF (not the LAP-14-STD held) and the complaint as
    a business justification, so the engine escalated instead of denying.
    """
    text = load_template(ROOT / "prompts", "extractor.v3").text

    assert "the item_id of the item they hold" in text
    assert "not a business justification" in text
