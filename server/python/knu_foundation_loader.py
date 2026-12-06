"""Stable loader for the restored KNU crawler Foundation probe."""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from knu_source_transport import IngestionError


def load_foundation(root: Path) -> ModuleType:
    probe_path = root / "knu_crawler_probe.py"
    registry_path = root / "configs" / "knu_board_registry.v0.2.json"
    if not probe_path.is_file() or not registry_path.is_file():
        raise IngestionError("foundation_invalid")
    module_name = (
        "route_s_foundation_"
        f"{hashlib.sha256(str(root).encode()).hexdigest()[:16]}"
    )
    specification = importlib.util.spec_from_file_location(
        module_name,
        probe_path,
    )
    if specification is None or specification.loader is None:
        raise IngestionError("foundation_invalid")
    module = importlib.util.module_from_spec(specification)
    sys.modules[module_name] = module
    try:
        specification.loader.exec_module(module)
    except Exception as error:
        sys.modules.pop(module_name, None)
        raise IngestionError("foundation_load_failed") from error
    return module


__all__ = ["load_foundation"]
