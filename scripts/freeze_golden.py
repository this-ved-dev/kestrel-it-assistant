"""Write the frozen golden set: ``eval/golden/{dev,test}.jsonl`` and ``manifest.json``.

Run this only after the owner has reviewed the label sample (``scripts/golden_sample.py``),
and pass ``--reviewed`` to record that. ``tests/unit/test_golden_frozen.py`` then fails if
the committed files ever drift from the generator.

Usage: uv run python scripts/freeze_golden.py --reviewed
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from datetime import date
from pathlib import Path

from kestrel.data.dataset import load_dataset
from kestrel.data.entitlements import load_entitlements
from kestrel.data.seed import SEED
from kestrel.evaluation.golden import (
    CLARIFY_MAX_TURNS,
    SIGNOFF_REQUIRED,
    SPLIT_SEED,
    TEST_FRACTION,
    build_golden_set,
    render_golden_files,
    split_cases,
)
from kestrel.retrieval.corpus import corpus_fingerprint

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "eval" / "golden"


def main() -> None:
    """Write the files and the manifest."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reviewed", action="store_true", help="the owner reviewed the sample")
    reviewed = parser.parse_args().reviewed
    if not reviewed:
        parser.error("pass --reviewed once the owner has reviewed the label sample")

    data = load_dataset(ROOT / "data" / "seed")
    ent = load_entitlements(ROOT / "policy" / "entitlements.yaml")
    cases = build_golden_set(data, ent)
    dev, test = split_cases(cases)
    files = render_golden_files(data, ent)

    OUT.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (OUT / name).write_text(text)

    manifest = {
        "frozen_on": date.today().isoformat(),
        "reviewed_by_owner": True,
        "total_cases": len(cases),
        "files": {
            name: {
                "cases": text.count("\n"),
                "sha256": hashlib.sha256(text.encode()).hexdigest(),
            }
            for name, text in sorted(files.items())
        },
        "inputs": {
            "dataset_seed": SEED,
            "dataset_as_of": data.as_of.isoformat(),
            "entitlements_version": ent.version,
            "policy_corpus_fingerprint": corpus_fingerprint(ROOT / "policy"),
        },
        "settings": {
            "split_seed": SPLIT_SEED,
            "test_fraction": TEST_FRACTION,
            "signoff_required_default": SIGNOFF_REQUIRED,
            "clarify_max_turns": CLARIFY_MAX_TURNS,
        },
        "counts": {
            "label_source": dict(sorted(Counter(c.label_source for c in cases).items())),
            "request_type": {
                "dev": dict(sorted(Counter(c.request_type.value for c in dev).items())),
                "test": dict(sorted(Counter(c.request_type.value for c in test).items())),
            },
            "outcome": dict(sorted(Counter(c.expected_outcome.value for c in cases).items())),
        },
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Wrote {len(dev)} dev and {len(test)} test cases to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
