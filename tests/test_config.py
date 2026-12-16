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


def test_fingerprint_placeholder_exists() -> None:
    assert (CONFIG / "fingerprint.yaml").is_file()
