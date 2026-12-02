"""Read the planned times and manage an explicitly armed, one-shot start."""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from math import ceil
from pathlib import Path

import yaml


@dataclass(frozen=True)
class Schedule:
    monitor_at: datetime
    opening_at: datetime

    def opening_seconds(self, now: datetime) -> int:
        return max(0, ceil((self.opening_at - now).total_seconds()))


def load_schedule(path: Path) -> Schedule:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Schedule must be a mapping")
    offset = data.get("timezone")
    if not isinstance(offset, str) or not re.fullmatch(r"[+-](?:[01][0-9]|2[0-3]):[0-5][0-9]", offset):
        raise ValueError("timezone requires a fixed UTC offset such as +08:00")
    minutes = int(offset[1:3]) * 60 + int(offset[4:])
    zone = timezone(timedelta(minutes=minutes if offset[0] == "+" else -minutes))

    def read_time(key: str) -> datetime:
        value = data.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2})?", value):
            value = datetime.fromisoformat(value)
        if not isinstance(value, datetime) or value.tzinfo is not None:
            raise ValueError(f"{key} requires a date and local time in the configured timezone")
        return value.replace(tzinfo=zone)

    return Schedule(read_time("monitor_at"), read_time("opening_at"))


class ScheduledStart:
    def __init__(self):
        self.deadline: datetime | None = None

    def arm(self, deadline: datetime, now: datetime) -> bool:
        if self.deadline is not None or deadline <= now:
            return False
        self.deadline = deadline
        return True

    def cancel(self) -> bool:
        if self.deadline is None:
            return False
        self.deadline = None
        return True

    def take_due(self, now: datetime) -> bool:
        if self.deadline is None or now < self.deadline:
            return False
        self.deadline = None
        return True
