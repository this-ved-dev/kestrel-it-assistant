"""The demo and evaluation clock (ADR 0013).

Evaluation runs must pin KESTREL_AS_OF to the dataset's as_of date, or fail. The demo
pins it in ``config/demo.env``. Everywhere else it stays unset (the system clock).
"""

from datetime import date
from pathlib import Path

import pytest
from dotenv import dotenv_values

from kestrel.config import Settings
from kestrel.data.dataset import load_dataset
from kestrel.errors import ConfigurationError
from kestrel.evaluation.clock import UnpinnedClockError, require_pinned_clock

ROOT = Path(__file__).resolve().parents[2]
DATASET_AS_OF = load_dataset(ROOT / "data" / "seed").as_of


def settings(**env: str) -> Settings:
    return Settings.from_env(env, ROOT)


class TestRequirePinnedClock:
    def test_the_dataset_date_passes_and_is_returned(self) -> None:
        assert date(2026, 11, 27) == DATASET_AS_OF

        assert require_pinned_clock(settings(KESTREL_AS_OF="2026-11-27"), DATASET_AS_OF) == (
            DATASET_AS_OF
        )

    def test_unset_fails_naming_the_variable_and_the_date(self) -> None:
        with pytest.raises(UnpinnedClockError, match=r"KESTREL_AS_OF.*unset.*2026-11-27"):
            require_pinned_clock(settings(), DATASET_AS_OF)

    @pytest.mark.parametrize("day", ["2026-11-28", "2025-11-27"])
    def test_a_different_date_fails(self, day: str) -> None:
        with pytest.raises(UnpinnedClockError, match=rf"{day}.*2026-11-27"):
            require_pinned_clock(settings(KESTREL_AS_OF=day), DATASET_AS_OF)

    def test_it_is_a_configuration_error(self) -> None:
        assert issubclass(UnpinnedClockError, ConfigurationError)


class TestWhereItIsPinned:
    def test_the_demo_profile_pins_the_dataset_date(self) -> None:
        demo = dotenv_values(ROOT / "config" / "demo.env")

        assert demo["KESTREL_AS_OF"] == DATASET_AS_OF.isoformat()

    def test_the_example_env_leaves_it_unset(self) -> None:
        example = dotenv_values(ROOT / ".env.example")

        assert "KESTREL_AS_OF" not in example  # only a comment there

    def test_the_default_is_the_system_clock(self) -> None:
        assert settings().as_of is None

    def test_every_evaluation_script_checks_the_clock(self) -> None:
        scripts = sorted((ROOT / "scripts").glob("*eval*.py"))

        assert scripts, "no evaluation scripts found"
        for script in scripts:
            assert "require_pinned_clock" in script.read_text(), script.name
