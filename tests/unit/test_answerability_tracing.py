"""Evaluation runs are traced (ADR 0012 follow-up): one trace per question, one session per run."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from kestrel.config import Settings
from kestrel.evaluation import answerability
from kestrel.evaluation.answerability import fabricating_responder, load_questions, run, summarise
from kestrel.factory import build_container
from kestrel.retrieval import answering, retriever
from kestrel.telemetry.setup import build_tracer_provider

ROOT = Path(__file__).resolve().parents[2]
QUESTIONS = load_questions(ROOT / "eval" / "answerability" / "questions.yaml")[:4]
OFFLINE = {
    "KESTREL_LLM_PROVIDER": "fake",
    "KESTREL_RECORDS": "memory",
    "KESTREL_VECTOR_STORE": "memory",
    "KESTREL_RETRIEVAL_MODELS": "fake",
    "KESTREL_AS_OF": "2026-11-27",
}


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    provider = build_tracer_provider(
        project_name="kestrel-eval", environment="eval", exporter=exporter
    )
    modules = (answerability, answering, retriever)
    originals = [m._tracer for m in modules]
    for m in modules:
        m._tracer = provider.get_tracer("test")
    yield exporter
    for m, original in zip(modules, originals, strict=True):
        m._tracer = original


@pytest.fixture
def rows(tmp_path: Path, spans: InMemorySpanExporter) -> list[answerability.Row]:
    settings = Settings.from_env({"KESTREL_DATA_DIR": str(tmp_path), **OFFLINE}, ROOT)
    with build_container(settings, environ={}, fake_responder=fabricating_responder) as c:
        return run(c.answerer, QUESTIONS, run_id="eval-test-1")


def by_name(spans: InMemorySpanExporter, name: str) -> list:  # type: ignore[type-arg]
    return [s for s in spans.get_finished_spans() if s.name == name]


def test_one_root_span_per_question_with_its_label_and_verdict(
    rows: list[answerability.Row], spans: InMemorySpanExporter
) -> None:
    roots = by_name(spans, "eval.question")

    assert len(roots) == len(QUESTIONS)
    for span, row in zip(roots, rows, strict=True):
        attrs = dict(span.attributes or {})
        assert span.parent is None
        assert attrs["openinference.span.kind"] == "CHAIN"
        assert attrs["kestrel.eval.question_id"] == row.question.id
        assert attrs["kestrel.eval.category"] == row.question.category
        assert attrs["kestrel.eval.expect"] == row.question.expect
        assert attrs["kestrel.eval.verdict"] == row.verdict
        assert attrs["input.value"] == row.question.question


def test_the_run_is_one_session_and_every_span_carries_it(
    rows: list[answerability.Row], spans: InMemorySpanExporter
) -> None:
    for span in spans.get_finished_spans():
        attrs = dict(span.attributes or {})
        assert attrs["session.id"] == "eval-test-1"
        assert attrs["kestrel.run_id"] == "eval-test-1"
        assert attrs["kestrel.env"] == "eval"


def test_the_answer_and_retrieval_spans_sit_under_their_question(
    rows: list[answerability.Row], spans: InMemorySpanExporter
) -> None:
    roots = {s.context.trace_id: s for s in by_name(spans, "eval.question")}

    for name in ("grounded_answer", "retrieve"):
        children = by_name(spans, name)
        assert len(children) == len(QUESTIONS)
        assert {s.context.trace_id for s in children} == set(roots)


def test_rows_record_their_trace_id(
    rows: list[answerability.Row], spans: InMemorySpanExporter
) -> None:
    roots = by_name(spans, "eval.question")

    assert [r.trace_id for r in rows] == [format(s.context.trace_id, "032x") for s in roots]
    assert summarise(rows)["rows"][0]["trace_id"] == rows[0].trace_id
