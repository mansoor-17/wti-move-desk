"""Phase 0 smoke tests: the repo skeleton from DESIGN.md §8.1 and §11 exists."""

import importlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

PACKAGES = ["ingest", "gateway", "fingerprint", "agents", "policies", "evals", "api"]

REQUIRED_FILES = [
    "CLAUDE.md",
    "DESIGN.md",
    "README.md",
    "docker-compose.yml",
    ".env.example",
    "Makefile",
    "docs/adr/ADR-000-template.md",
    ".claude/commands/explain-design.md",
    ".claude/commands/break-it.md",
    ".claude/commands/adr.md",
    ".claude/commands/phase-check.md",
    ".claude/agents/pit-reviewer.md",
]


@pytest.mark.parametrize("name", PACKAGES)
def test_package_imports(name: str) -> None:
    importlib.import_module(name)


@pytest.mark.parametrize("rel", REQUIRED_FILES)
def test_required_file_exists(rel: str) -> None:
    assert (ROOT / rel).is_file(), f"missing {rel}"


def test_pit_reviewer_has_frontmatter() -> None:
    text = (ROOT / ".claude/agents/pit-reviewer.md").read_text()
    assert text.startswith("---\nname: pit-reviewer\n")
