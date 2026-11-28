"""The answer prompt (``grounded_answer.v3``): passages first, then the question.

Passages are numbered with lineage headers, and the question sits inside the
untrusted-content delimiters. Reading the reply is in ``test_evidence_answers.py``.
"""

from pathlib import Path

from kestrel.domain.prompts import TextBlock, wrap_untrusted
from kestrel.domain.retrieval import Candidate, Chunk
from kestrel.prompting import load_template
from kestrel.retrieval.generation import (
    EVIDENCE_TEMPLATE_ID,
    evidence_prompt,
)

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = load_template(ROOT / "prompts", EVIDENCE_TEMPLATE_ID)


def passage(code: str, title: str, text: str = "text", **meta: str) -> Candidate:
    metadata = {
        "doc_id": "KES-IT-EQ-001",
        "title": "Kestrel IT Equipment Standard",
        "section_code": code,
        "section_title": title,
        "version": "3.1",
        "effective_date": "2026-07-01",
        "source_file": "equipment_standard.md",
    } | meta
    body = f"Kestrel IT Equipment Standard > {code} {title}\n{text}"
    return Candidate(Chunk(f"equipment_standard.md#{code}#0", body, metadata), score=1.0)


PASSAGES = [
    passage("EQ-4.1", "Laptop refresh cycle", "Laptops are refreshed every 48 months."),
    passage("EQ-4.2", "Early replacement", "A confirmed fault qualifies."),
    passage("EQ-5.1", "Monitor limits", "Up to the bundle maximum."),
]


class TestPrompt:
    def test_passages_are_numbered_with_lineage_headers(self) -> None:
        prompt = evidence_prompt("How often?", PASSAGES, TEMPLATE)
        (block,) = prompt.messages[0].blocks
        assert isinstance(block, TextBlock)

        assert (
            "[1] Kestrel IT Equipment Standard | EQ-4.1 Laptop refresh cycle | v3.1, effective "
            "2026-07-01 | equipment_standard.md\nLaptops are refreshed every 48 months."
        ) in block.text
        assert "[3] Kestrel IT Equipment Standard | EQ-5.1" in block.text

    def test_the_question_is_delimited_and_comes_after_the_passages(self) -> None:
        prompt = evidence_prompt("How often?", PASSAGES, TEMPLATE)
        (block,) = prompt.messages[0].blocks
        assert isinstance(block, TextBlock)

        assert block.text.endswith(wrap_untrusted("How often?"))
        assert block.text.index("[3]") < block.text.index("<employee_message>")

    def test_prompt_records_the_template_version(self) -> None:
        prompt = evidence_prompt("q", PASSAGES, TEMPLATE)

        assert (prompt.template_id, prompt.template_version) == (
            EVIDENCE_TEMPLATE_ID,
            TEMPLATE.version,
        )
        assert prompt.role == "answerer"
