"""The composition root with the real local retrieval models (no Foundry, no disk)."""

from pathlib import Path

import pytest

from kestrel.adapters.cross_encoder.reranker import CrossEncoderReranker
from kestrel.adapters.sentence_transformers.embedder import SentenceTransformerEmbedder
from kestrel.config import Settings
from kestrel.factory import build_container

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]


def test_the_default_retrieval_models_are_wired(tmp_path: Path) -> None:
    env = {
        "KESTREL_DATA_DIR": str(tmp_path),
        "KESTREL_LLM_PROVIDER": "fake",
        "KESTREL_RECORDS": "memory",
        "KESTREL_VECTOR_STORE": "memory",
    }

    with build_container(Settings.from_env(env, ROOT), environ={}) as c:
        result = c.retriever.retrieve("How often are laptops replaced?", "KES-1001", "policy_all")

        assert isinstance(c.index.embedder, SentenceTransformerEmbedder)
        assert isinstance(c.retriever._reranker, CrossEncoderReranker)  # noqa: SLF001
        assert result.supported and result.passages[0].chunk.section_code == "EQ-4.1"
