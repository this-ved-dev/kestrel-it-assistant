"""The app's policy answers use the real local retrieval models (downloads once)."""

from pathlib import Path

import pytest

from kestrel.adapters.cross_encoder.reranker import CrossEncoderReranker
from kestrel.adapters.fake.model import FakeModel
from kestrel.adapters.files.entitlements import YamlEntitlementCatalog
from kestrel.adapters.sentence_transformers.embedder import SentenceTransformerEmbedder
from kestrel.adapters.sqlite.access import SqliteRecordAccess
from kestrel.config import Settings
from kestrel.factory import _answerer, build_clock, build_index, prepare_database
from kestrel.orchestration.model_registry import ModelRegistry

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]


def test_the_default_retrieval_models_are_wired(tmp_path: Path) -> None:
    env = {"KESTREL_DATA_DIR": str(tmp_path), "KESTREL_VECTOR_STORE": "memory"}
    settings = Settings.from_env(env, ROOT)
    path = prepare_database(settings)
    answerer = _answerer(
        settings,
        SqliteRecordAccess(path, build_clock(settings)),
        YamlEntitlementCatalog(settings.policy_dir / "entitlements.yaml"),
        FakeModel(),
        ModelRegistry.from_yaml(settings.models_config),
    )

    result = answerer.retriever.retrieve(
        "How often are laptops replaced?", "KES-1001", "policy_all"
    )

    assert isinstance(build_index(settings).embedder, SentenceTransformerEmbedder)
    assert isinstance(answerer.retriever._reranker, CrossEncoderReranker)  # noqa: SLF001
    assert result.supported and result.passages[0].chunk.section_code == "EQ-4.1"
