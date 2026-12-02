from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from petitplanet_zero.schedule import ScheduledStart, load_schedule


def test_planned_times_and_countdown_use_the_configured_offset():
    path = Path(__file__).resolve().parents[1] / "config" / "schedule.example.yaml"
    schedule = load_schedule(path)
    assert schedule.monitor_at.isoformat() == "2026-12-04T06:00:00+08:00"
    assert schedule.opening_at.isoformat() == "2026-12-04T09:00:00+08:00"
    assert schedule.monitor_at.astimezone(UTC) == datetime(2026, 12, 3, 22, tzinfo=UTC)
    now_elsewhere = datetime(2026, 12, 3, 17, tzinfo=timezone(timedelta(hours=-5)))
    assert schedule.opening_seconds(now_elsewhere) == 3 * 3600
    assert schedule.opening_seconds(schedule.opening_at - timedelta(milliseconds=1)) == 1
    assert schedule.opening_seconds(schedule.opening_at + timedelta(days=1)) == 0


def test_scheduled_start_is_explicit_cancelable_and_one_shot():
    scheduler = ScheduledStart()
    now = datetime(2026, 12, 4, 1, tzinfo=UTC)
    due = now + timedelta(seconds=1)
    assert not scheduler.take_due(due)
    assert not scheduler.arm(now, now)
    assert scheduler.arm(due, now)
    assert not scheduler.arm(due, now)
    assert not scheduler.take_due(now)
    assert scheduler.cancel()
    assert not scheduler.take_due(due)
    assert scheduler.arm(due, now)
    assert scheduler.take_due(due + timedelta(minutes=30))
    assert not scheduler.take_due(due + timedelta(minutes=31))


@pytest.mark.parametrize("offset, monitor_at", [
    ("Asia/Taipei", "2026-12-04 06:00"), ("+08:60", "2026-12-04 06:00"),
    ("+08:00", "2026-12-04"), ("+08:00", "2026-12-04T06:00:00+08:00"),
])
def test_schedule_rejects_unsupported_offset_or_invalid_time(tmp_path, offset, monitor_at):
    path = tmp_path / "schedule.yaml"
    path.write_text(f'timezone: "{offset}"\nmonitor_at: "{monitor_at}"\nopening_at: 2026-12-04 09:00:00\n',
                    encoding="utf-8")
    with pytest.raises(ValueError):
        load_schedule(path)
