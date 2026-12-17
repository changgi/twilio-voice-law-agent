"""The test-recording switch for demo packages.

The service's default is that nothing is recorded.  A demo call needs one
recorded line, so a guarded window can be opened for a few minutes and it closes
by itself.  Both the TwiML (``<Start><Recording>``) and the spoken privacy
answer read this same state — on the fourth live call the greeting announced a
recording while the privacy answer said the call was not recorded, because the
two read different switches.
"""

from __future__ import annotations

import time
from typing import Dict, Optional

MAX_MINUTES = 120.0
DEFAULT_MINUTES = 20.0

_WINDOW: Dict[str, float] = {"until": 0.0}


def open_window(minutes: float = DEFAULT_MINUTES) -> float:
    minutes = max(1.0, min(MAX_MINUTES, float(minutes)))
    _WINDOW["until"] = time.time() + minutes * 60
    return _WINDOW["until"]


def close_window() -> None:
    _WINDOW["until"] = 0.0


def window_until() -> Optional[float]:
    return _WINDOW["until"] if time.time() < _WINDOW["until"] else None


def active(env_flag: bool = False) -> bool:
    """True when a test recording was asked for (deployment flag or window)."""
    return bool(env_flag) or time.time() < _WINDOW["until"]
