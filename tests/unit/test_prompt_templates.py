"""Prompt templates live in ``prompts/<name>.v<n>.md``; the version is a content hash."""

from pathlib import Path

import pytest

from kestrel.prompting import load_template


def test_loads_a_versioned_template(tmp_path: Path) -> None:
    (tmp_path / "router.v1.md").write_text("Route the request.\n")

    template = load_template(tmp_path, "router.v1")

    assert template.template_id == "router.v1"
    assert template.text == "Route the request."
    assert len(template.version) == 12


def test_template_ids_must_carry_a_version(tmp_path: Path) -> None:
    (tmp_path / "router.md").write_text("x")

    with pytest.raises(ValueError, match=r"\.v<n>"):
        load_template(tmp_path, "router")


def test_missing_template(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="critic.v1"):
        load_template(tmp_path, "critic.v1")
