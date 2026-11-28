"""Load retrieval profiles and model names from ``config/retrieval_profiles.yaml``."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from kestrel.domain.retrieval import RetrievalProfile
from kestrel.errors import ConfigurationError

__all__ = ["ConfigurationError", "RetrievalModels", "load_profiles", "parse_profiles"]

_REQUIRED = (
    "mode",
    "rerank",
    "top_n",
    "candidate_k",
    "max_chunks_per_doc",
    "filter_role",
    "filter_location",
)
_OPTIONAL = ("description", "min_score", "section_groups")


@dataclass(frozen=True)
class RetrievalModels:
    """Local models for retrieval."""

    embedder: str
    embedder_revision: str
    query_prefix: str
    reranker: str
    reranker_revision: str


def load_profiles(path: Path) -> dict[str, RetrievalProfile]:
    """Parse the profiles in a YAML file."""
    return parse_profiles(_read(path))


def load_models(path: Path) -> RetrievalModels:
    """Parse the ``models`` block of the same file."""
    models = _read(path).get("models")
    if not isinstance(models, Mapping) or not {"embedder", "reranker"} <= set(models):
        raise ConfigurationError(f"{path.name}: models needs embedder and reranker")
    return RetrievalModels(
        embedder=str(models["embedder"]),
        embedder_revision=_commit(models, "embedder_revision", path),
        query_prefix=str(models.get("query_prefix", "")),
        reranker=str(models["reranker"]),
        reranker_revision=_commit(models, "reranker_revision", path),
    )


_COMMIT = re.compile(r"[0-9a-f]{40}")


def _commit(models: Mapping[str, Any], key: str, path: Path) -> str:
    """A full Hub commit hash; a branch, tag or short hash could move."""
    value = str(models.get(key) or "")
    if not _COMMIT.fullmatch(value):
        raise ConfigurationError(f"{path.name}: models.{key} must be a 40-character commit hash")
    return value


def parse_profiles(data: Mapping[str, Any]) -> dict[str, RetrievalProfile]:
    """Validate and build every profile.

    Raises:
        ConfigurationError: On a missing or unknown key, or an invalid value.
    """
    raw = data.get("profiles")
    if not isinstance(raw, Mapping) or not raw:
        raise ConfigurationError("profiles must be a non-empty mapping")
    return {str(name): _profile(str(name), values) for name, values in raw.items()}


def _profile(name: str, values: Any) -> RetrievalProfile:
    if not isinstance(values, Mapping):
        raise ConfigurationError(f"profile {name}: must be a mapping")
    unknown = sorted(set(values) - set(_REQUIRED) - set(_OPTIONAL))
    if unknown:
        raise ConfigurationError(f"profile {name}: unknown key(s) {', '.join(unknown)}")
    missing = [key for key in _REQUIRED if key not in values]
    if missing:
        raise ConfigurationError(f"profile {name}: missing key(s) {', '.join(missing)}")
    groups = values.get("section_groups")
    min_score = values.get("min_score")
    try:
        return RetrievalProfile(
            name=name,
            description=str(values.get("description", "")),
            mode=values["mode"],
            rerank=bool(values["rerank"]),
            top_n=int(values["top_n"]),
            candidate_k=int(values["candidate_k"]),
            max_chunks_per_doc=int(values["max_chunks_per_doc"]),
            min_score=None if min_score is None else float(min_score),
            filter_role=bool(values["filter_role"]),
            filter_location=bool(values["filter_location"]),
            section_groups=None if groups is None else tuple(str(g) for g in groups),
        )
    except (TypeError, ValueError) as exc:
        raise ConfigurationError(f"profile {name}: {exc}") from exc


def _read(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ConfigurationError(f"{path.name}: expected a mapping")
    return data
