"""Retrieval profiles are configuration (brief section 4.2), validated at load."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from kestrel.retrieval.profiles import (
    ConfigurationError,
    load_models,
    load_profiles,
    parse_profiles,
)

ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / "config" / "retrieval_profiles.yaml"


def raw() -> dict[str, Any]:
    return yaml.safe_load(PATH.read_text())


def test_the_two_profiles_exist() -> None:
    profiles = load_profiles(PATH)

    assert set(profiles) == {"policy_all", "policy_for_role"}
    assert profiles["policy_for_role"].filter_role and profiles["policy_for_role"].filter_location
    assert not profiles["policy_all"].filter_role
    assert not profiles["policy_all"].filter_location
    assert all(p.section_groups is None for p in profiles.values())


def test_section_groups_are_read_when_a_profile_names_them() -> None:
    data = raw()
    data["profiles"]["policy_for_role"]["section_groups"] = ["EQ-2", "EQ-3"]

    assert parse_profiles(data)["policy_for_role"].section_groups == ("EQ-2", "EQ-3")


def test_week6_measured_defaults_are_kept() -> None:
    """Week 6's retrieval experiment chose hybrid + rerank, 5 passages from 20 candidates."""
    p = load_profiles(PATH)["policy_all"]

    assert (p.mode, p.rerank, p.top_n, p.candidate_k) == ("hybrid", True, 5, 20)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"mode": "magic"}, "mode"),
        ({"top_n": 0}, "top_n"),
        ({"candidate_k": 2}, "candidate_k"),
        ({"max_chunks_per_doc": 0}, "max_chunks_per_doc"),
        ({"rerank": False}, "min_score"),
    ],
)
def test_invalid_profiles_are_rejected(change: dict[str, Any], message: str) -> None:
    data = raw()
    data["profiles"]["policy_all"].update(change)

    with pytest.raises(ConfigurationError, match=message):
        parse_profiles(data)


def test_unknown_keys_are_rejected() -> None:
    data = raw()
    data["profiles"]["policy_all"]["top_k"] = 5

    with pytest.raises(ConfigurationError, match="top_k"):
        parse_profiles(data)


def test_missing_keys_are_rejected() -> None:
    data = raw()
    del data["profiles"]["policy_for_role"]["mode"]

    with pytest.raises(ConfigurationError, match="policy_for_role: missing key.*mode"):
        parse_profiles(data)


@pytest.mark.parametrize("bad", [{}, {"profiles": {}}, {"profiles": {"p": "not a mapping"}}])
def test_malformed_files_are_rejected(bad: dict[str, Any]) -> None:
    with pytest.raises(ConfigurationError):
        parse_profiles(bad)


def test_models_block_names_the_week6_models() -> None:
    models = load_models(PATH)

    assert models.embedder == "sentence-transformers/all-MiniLM-L6-v2"
    assert models.reranker == "cross-encoder/ms-marco-MiniLM-L-6-v2"
    assert models.query_prefix == ""


def test_each_model_is_pinned_to_a_commit() -> None:
    """A moved ``main`` on the Hub never changes what the index or the reranker runs."""
    models = load_models(PATH)

    assert models.embedder_revision == "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
    assert models.reranker_revision == "233902d25c440f23af6f7d6e94d2946bac0bee0a"


@pytest.mark.parametrize("revision", ["main", "", "1110a243"])
def test_a_revision_must_be_a_full_commit_hash(tmp_path: Path, revision: str) -> None:
    text = PATH.read_text().replace("1110a243fdf4706b3f48f1d95db1a4f5529b4d41", revision)
    path = tmp_path / "p.yaml"
    path.write_text(text)

    with pytest.raises(ConfigurationError, match="embedder_revision"):
        load_models(path)


def test_models_block_is_required(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text("profiles: {}\n")

    with pytest.raises(ConfigurationError, match="models"):
        load_models(path)


def test_a_file_that_is_not_a_mapping_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text("- a list\n")

    with pytest.raises(ConfigurationError, match="mapping"):
        load_profiles(path)
