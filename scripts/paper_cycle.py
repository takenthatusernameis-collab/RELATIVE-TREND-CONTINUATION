#!/usr/bin/env python3
"""Execute exactly one deterministic paper cycle."""
from __future__ import annotations

import json

from relative_trend.runner import run_cycle


if __name__ == "__main__":
    print(json.dumps(run_cycle(), sort_keys=True, indent=2, default=str))
