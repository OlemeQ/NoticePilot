"""Compatibility import for the package-owned personal calendar config."""

from __future__ import annotations

import sys
from pathlib import Path


_PACKAGE_ROOT = (
    Path(__file__).resolve().parents[2] / "packages" / "noticepilot-knu-crawler"
)
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from noticepilot_published_notice_personal_config import *  # noqa: E402,F403
from noticepilot_published_notice_personal_config import __all__  # noqa: E402,F401
