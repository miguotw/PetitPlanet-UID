"""Load general login timing settings from YAML."""

from pathlib import Path

import yaml

from .recovery import RecoveryPolicy


def load_policy(path: Path) -> RecoveryPolicy:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Login policy must be a mapping")
    defaults = RecoveryPolicy()
    return RecoveryPolicy(max_attempts=data.get("max_attempts", defaults.max_attempts),
                          cooldown=data.get("cooldown_seconds", defaults.cooldown))
