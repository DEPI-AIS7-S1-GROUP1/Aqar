"""The USE_REAL_* service switches.

One rule for every switch: "1", "true" or "yes" (any case, surrounding spaces ignored)
turns it on. Anything else, including unset or empty, leaves it off (fake service).
"""

import os

_ON_VALUES = frozenset({"1", "true", "yes"})


def use_real(name: str) -> bool:
    """True when the environment variable ``name`` (e.g. "USE_REAL_AGENT") is on."""
    return (os.getenv(name) or "").strip().lower() in _ON_VALUES
