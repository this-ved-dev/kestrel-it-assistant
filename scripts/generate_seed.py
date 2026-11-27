"""Rewrite data/seed/*.json from the generator in kestrel.data.seed (fixed seed)."""

from pathlib import Path

from kestrel.data.seed import render_seed_files

SEED_DIR = Path(__file__).resolve().parents[1] / "data" / "seed"


def main() -> None:
    """Write each seed file and print what was written."""
    SEED_DIR.mkdir(parents=True, exist_ok=True)
    for name, text in render_seed_files().items():
        (SEED_DIR / name).write_text(text, encoding="utf-8")
        print(f"wrote {SEED_DIR / name}")


if __name__ == "__main__":
    main()
