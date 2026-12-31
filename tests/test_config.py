"""Phase 0 smoke tests: config files from DESIGN.md §8.3 parse and carry the hard caps."""

from pathlib import Path

import yaml

CONFIG = Path(__file__).resolve().parent.parent / "config"


def load(name: str) -> dict:
    return yaml.safe_load((CONFIG / name).read_text())


def test_budget_caps_present() -> None:
    budget = load("budget.yaml")
    assert budget["per_run_usd"] == 0.50
    assert set(budget["monthly_usd"]) == {"openai", "deepseek", "anthropic"}


def test_pit_defaults() -> None:
    pit = load("pit.yaml")
    assert pit["staleness_policy"] == "strict"
    assert pit["max_followup_rounds"] == 1
    assert pit["human_approval"] is False


def test_model_profiles() -> None:
    models = load("models.yaml")
    assert set(models["profiles"]) == {"dev", "eval"}
    # Eval profile must be pinned (CLAUDE.md rule 8).
    assert models["profiles"]["eval"]["desks"] == "openai/gpt-5.4-mini-2026-03-17"


def test_fingerprint_uses_round_untuned_thresholds() -> None:
    f = load("fingerprint.yaml")
    assert (f["noticeable_z"], f["big_z"], f["lookback_changes"]) == (1.0, 2.0, 20)
    # These close after 14:30 ET, so they may not be among the inputs (DESIGN.md §2.3).
    assert not set(f["closes_after_cutoff"]) & set(f["series"].values())


def test_dev_days_are_outside_the_test_window() -> None:
    days = load("eval_days.yaml")
    assert len(days["dev"]) == 5
    assert max(days["dev"]) < days["test_window_opens"]
    # Already looked at while building, so they can't be fair test days.
    assert {str(d) for d in days["excluded_from_tests"]} == {"2026-03-04", "2026-03-05"}
