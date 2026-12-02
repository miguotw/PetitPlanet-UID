"""Load the desktop auto-entry behavior from its fixed YAML profile."""

from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class EntryPolicy:
    retry_cooldown_ms: int = 5000
    retry_jitter_ms: int = 0
    start_delay_max_ms: int = 0


def load_entry_policy(path: Path) -> EntryPolicy:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("設定內容須為 YAML 對應表")
    defaults = EntryPolicy()
    keys = ("retry_cooldown_ms", "retry_jitter_ms", "start_delay_max_ms")
    if data.keys() - set(keys):
        raise ValueError("包含不支援的設定欄位")
    values = {key: data.get(key, getattr(defaults, key)) for key in keys}
    for key, value in values.items():
        if type(value) is not int or value < 0:
            raise ValueError(f"{key} 必須是非負整數")
    if values["retry_cooldown_ms"] - values["retry_jitter_ms"] < 5000:
        raise ValueError("重試冷卻扣除隨機浮動後須至少為 5000 毫秒")
    return EntryPolicy(**values)
