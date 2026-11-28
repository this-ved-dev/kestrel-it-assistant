"""One span per model call: model, role, tokens, cost and time (ADR 0037).

Used by every caller that has no model span of its own (the classifier, the extractor,
the clarifier and the grounded answer; ReAct records its own). The span never holds the
prompt, the system text or the answer.
"""

from __future__ import annotations

from opentelemetry import trace
from opentelemetry.trace import StatusCode

from kestrel.domain.cost import Prices, cost_usd
from kestrel.domain.llm import CallSettings, LLMError, LLMResult
from kestrel.domain.prompts import Prompt
from kestrel.ports.models import ModelProvider

SPAN_NAME = "model.call"
_tracer = trace.get_tracer(__name__)


def traced_complete(
    provider: ModelProvider, prompt: Prompt, call: CallSettings, prices: Prices
) -> tuple[LLMResult, float]:
    """Call the model inside a ``model.call`` span; the result and its cost.

    Raises:
        LLMError: Whatever the provider raised, after the span records the failure.
    """
    with _tracer.start_as_current_span(SPAN_NAME) as span:
        span.set_attributes(
            {
                "openinference.span.kind": "LLM",
                "llm.model_name": call.deployment,
                "kestrel.model.role": prompt.role,
                "kestrel.prompt.template_id": prompt.template_id,
                "kestrel.prompt.template_version": prompt.template_version,
                "llm.invocation_parameters.max_tokens": call.max_tokens,
            }
        )
        try:
            llm = provider.complete(prompt, call)
        except LLMError as exc:
            span.set_attribute("kestrel.model.error", type(exc).__name__)
            span.set_status(StatusCode.ERROR, type(exc).__name__)
            raise
        cost = cost_usd(llm, prices)
        span.set_attributes(
            {
                "llm.token_count.prompt": (
                    llm.input_tokens + llm.cache_read_tokens + llm.cache_write_tokens
                ),
                "llm.token_count.completion": llm.output_tokens,
                "llm.token_count.prompt_details.cache_read": llm.cache_read_tokens,
                "llm.token_count.prompt_details.cache_write": llm.cache_write_tokens,
                "kestrel.cost_usd": cost,
            }
        )
        return llm, cost
