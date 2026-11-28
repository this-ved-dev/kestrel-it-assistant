"""Download the two retrieval models at their pinned commits into the Hugging Face cache.

Usage::

    uv run python scripts/fetch_models.py

The Dockerfile runs it at build time, so the container answers policy questions with
``HF_HUB_OFFLINE=1`` and never downloads at run time. Locally the models download on
first use instead. Only the files sentence-transformers loads are fetched: no ONNX,
OpenVINO or TensorFlow weights.
"""

from __future__ import annotations

import sys
from pathlib import Path

from huggingface_hub import snapshot_download

from kestrel.retrieval.profiles import load_models

ROOT = Path(__file__).resolve().parents[1]
FILES = ["*.json", "*.txt", "model.safetensors", "README.md"]


def main() -> int:
    """Fetch both models; prints one line each."""
    models = load_models(ROOT / "config" / "retrieval_profiles.yaml")
    for repo, revision in (
        (models.embedder, models.embedder_revision),
        (models.reranker, models.reranker_revision),
    ):
        snapshot_download(repo_id=repo, revision=revision, allow_patterns=FILES)
        print(f"fetched {repo} at {revision[:12]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
