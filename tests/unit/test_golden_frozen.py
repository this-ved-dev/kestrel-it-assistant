"""The frozen golden set: committed files must match the generator and the manifest.

If this fails after a policy, dataset or generator change, the labels moved. Review the
change, re-run ``scripts/freeze_golden.py`` and record why in the PR. Never edit the JSONL
by hand.
"""

import hashlib
import json
from pathlib import Path

from kestrel.data.dataset import load_dataset
from kestrel.evaluation.golden import render_golden_files
from tests.factories import entitlements

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = ROOT / "eval" / "golden"


def test_committed_files_match_the_generator() -> None:
    rendered = render_golden_files(load_dataset(ROOT / "data" / "seed"), entitlements())

    for name, text in rendered.items():
        assert (GOLDEN / name).read_text() == text, name


def test_manifest_matches_the_committed_files() -> None:
    manifest = json.loads((GOLDEN / "manifest.json").read_text())

    for name in ("dev.jsonl", "test.jsonl"):
        data = (GOLDEN / name).read_bytes()
        entry = manifest["files"][name]
        assert entry["sha256"] == hashlib.sha256(data).hexdigest(), name
        assert entry["cases"] == len(data.splitlines()), name
    assert manifest["total_cases"] >= 250
    assert manifest["reviewed_by_owner"] is True
