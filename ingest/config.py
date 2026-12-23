"""Load config/*.yaml once."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml


class _Loader(yaml.SafeLoader):
    """Plain YAML keeps the last of two equal keys, silently dropping the first block."""

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(k, deep=True) for k, _ in node.value]
        repeated = sorted({str(k) for k in keys if keys.count(k) > 1})
        if repeated:
            raise ValueError(f"repeated key {repeated} in config, line {node.start_mark.line + 1}")
        return super().construct_mapping(node, deep)


CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@cache
def load(name: str) -> dict[str, Any]:
    return yaml.load((CONFIG_DIR / name).read_text(), Loader=_Loader) or {}


def sources() -> dict[str, Any]:
    return load("sources.yaml")
