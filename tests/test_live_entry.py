from dataclasses import replace
from datetime import UTC, datetime, timedelta
from random import Random
from threading import Event
from types import SimpleNamespace

import pytest

from petitplanet_zero import live_entry
from petitplanet_zero.capture import win32
from petitplanet_zero.capture.win32 import ClientArea, ProcessIdentity
from petitplanet_zero.client_process import ClientEvent
from petitplanet_zero.entry import EntryStage
from petitplanet_zero.entry_policy import EntryPolicy
from petitplanet_zero.fsm import State
from petitplanet_zero.main import Sample
from petitplanet_zero.ocr import TextHit
from petitplanet_zero.rules import Rule, RuleBook
from petitplanet_zero.vision import Observation


@pytest.fixture
def entry_harness(monkeypatch):
    calls = []
    frame = None
    monitor = SimpleNamespace(target=(12, ClientArea(0, 0, 1280, 720, 120)),
                              owner=(44, ProcessIdentity("game.exe", 1)), sample=lambda **_: frame)
    rules = RuleBook((
        Rule(State.HOME, "server_action", frozenset({"開始遊戲"}), None, 0.8),
        Rule(State.CLOSED, "closed", frozenset({"尚未開服"}), None, 0.8),
        Rule(State.CONFIRM_DIALOG, "dialog", frozenset(), None, 0.8, confirmation_button=True),
        Rule(State.PROGRESS, "progress", frozenset(), None, 0.8, progress_bar=True),
        Rule(State.IN_GAME, "game", frozenset({"遊戲內"}), None, 0.8),
    ), frozenset({"server_action", "closed", "dialog", "progress", "game"}), {}, 15)

    class Process:
        def owners(self):
            return (monitor.owner,) if monitor.owner else ()

    monkeypatch.setattr(live_entry, "ClientProcess", lambda _: Process())
    monkeypatch.setattr(live_entry, "foreground_window", lambda: 12)
    monkeypatch.setattr(live_entry, "click_client", lambda _, hwnd, owner, area, point, cancelled:
                        calls.append((hwnd, owner, point)) if not cancelled() else None)
    stop = Event()
    opening_at = datetime(2026, 12, 4, 1, tzinfo=UTC)
    wall_now = opening_at - timedelta(minutes=1)
    controller = live_entry.LiveEntry("Client", "game.exe", opening_at, monitor, rules, stop, stop.is_set,
                                      wall_clock=lambda: wall_now, random_integer=lambda low, high: (low + high) // 2)

    empty = {name: Observation(name, "initial", (), ()) for name in rules.regions}
    observations = {
        State.HOME: Observation("server_action", "initial", (TextHit("開始遊戲", .96, ((600.0, 570.0), (680.0, 590.0))),), ()),
        State.CLOSED: Observation("closed", "initial", (TextHit("尚未開服", .95, ()),), (), confirmation=(752, 455)),
        State.CONFIRM_DIALOG: Observation("dialog", "initial", (), (), confirmation=(752, 455)),
        State.PROGRESS: Observation("progress", "initial", (), (), progress=.5),
        State.IN_GAME: Observation("game", "initial", (TextHit("遊戲內", .95, ()),), ()),
    }

    def tick(state, elapsed, *, focused=True, issue=None, signature=None, click_bounds=None):
        nonlocal frame, wall_now
        frame = Sample(issue)
        if not issue:
            observation = replace(observations[state], dialog_signature=signature, click_bounds=click_bounds)
            frame = Sample(None, tuple({**empty, observation.region: observation}.values()))
        wall_now = opening_at + timedelta(seconds=elapsed - 60)
        return controller.tick(frame, state, focused, elapsed)

    return controller, tick, calls, monitor.owner


def test_first_start_delay_reuses_one_draw_and_discards_stale_screen(entry_harness):
    controller, tick, calls, owner = entry_harness
    controller._policy = EntryPolicy(start_delay_max_ms=200)
    draws = []

    def draw(low, high):
        draws.append((low, high))
        return high

    controller._random_integer = draw
    assert tick(State.HOME, 0) is None
    assert tick(State.HOME, 0.1) is None
    assert draws == [(0, 200)]
    assert tick(State.HOME, 0.15, focused=False) is None
    assert tick(State.HOME, 0.25) is None
    assert calls == []
    assert tick(State.HOME, 0.5) == "已點選開始遊戲"
    assert draws == [(0, 200), (0, 200), (620, 660), (575, 585)]
    assert calls == [(12, owner, (660, 585))]


@pytest.mark.parametrize("use_high,deadline", [(False, 5.5), (True, 6.5)])
def test_retry_uses_one_draw_on_dismissal_and_honors_cooldown_bounds(entry_harness, use_high, deadline):
    controller, tick, _, _ = entry_harness
    controller._policy = EntryPolicy(retry_cooldown_ms=5500, retry_jitter_ms=500)
    draws = []

    def draw(low, high):
        draws.append((low, high))
        return high if use_high else low

    controller._random_integer = draw
    assert tick(State.CLOSED, 0.5) == "已關閉未開服提示"
    assert tick(State.HOME, 0.6) is None
    assert tick(State.HOME, deadline - 0.001) is None
    assert draws == [(-500, 500)]
    assert tick(State.HOME, deadline) == "已點選開始遊戲"


def test_confirmation_uses_verified_interior_when_bounds_are_available(entry_harness):
    controller, tick, calls, owner = entry_harness
    controller._random_integer = lambda low, high: low
    assert tick(State.CONFIRM_DIALOG, 0, click_bounds=(652, 430, 852, 480))
    assert calls == [(12, owner, (702, 442))]


def test_start_click_can_use_real_random_sampler_with_float_ocr_bounds(entry_harness):
    controller, tick, calls, owner = entry_harness
    controller._random_integer = Random(0).randint
    assert tick(State.HOME, 0) == "已點選開始遊戲"
    (hwnd, clicked_owner, (x, y)), = calls
    assert (hwnd, clicked_owner) == (12, owner)
    assert type(x) is int and 620 <= x <= 660
    assert type(y) is int and 575 <= y <= 585


def test_live_entry_waits_for_foreground_then_clicks(entry_harness, monkeypatch):
    controller, tick, clicks, owner = entry_harness
    capture = SimpleNamespace(locate_executable_window=lambda: (12, *owner))
    foreground = 99
    activation_requests = []

    def activate(title, hwnd, window_owner, cancelled):
        nonlocal foreground
        activation_requests.append((title, hwnd, window_owner))
        if len(activation_requests) == 2:
            foreground = hwnd
            return True
        return False

    monkeypatch.setattr(live_entry, "foreground_window", lambda: foreground)
    monkeypatch.setattr(live_entry, "activate_client", activate)
    assert controller.prepare_foreground(capture, 0) == "Windows 尚未將遊戲切到前景，自動點擊會等候"
    assert tick(State.HOME, 0, focused=False) is None
    assert clicks == []
    assert controller.prepare_foreground(capture, 0.5) is None
    assert activation_requests == [("Client", 12, owner)]
    assert controller.prepare_foreground(capture, 1) is None
    assert tick(State.HOME, 1) == "已點選開始遊戲"
    assert controller.prepare_foreground(capture, 2) is None
    controller.stop.set()
    foreground = 99
    assert controller.prepare_foreground(capture, 3) is None
    assert activation_requests == [("Client", 12, owner)] * 2
    assert clicks == [(12, owner, (640, 580))]


def test_minimized_window_waits_for_async_restore(monkeypatch):
    minimized = True
    requested = []
    monkeypatch.setattr(win32, "_is_minimized", lambda hwnd: minimized)
    monkeypatch.setattr(win32, "_show_async", lambda hwnd, mode: requested.append((hwnd, mode)))
    monkeypatch.setattr(win32, "_set_foreground", lambda hwnd: requested.append(hwnd))
    monkeypatch.setattr(win32, "foreground_window", lambda: 99 if minimized else 12)
    assert not win32.request_foreground(12)
    assert requested == [(12, win32._SW_RESTORE), 12]
    minimized = False
    assert win32.request_foreground(12)
    assert requested == [(12, win32._SW_RESTORE), 12]


def test_live_entry_clicks_verified_controls_and_ends_in_game_before_scheduled_opening(entry_harness):
    controller, tick, calls, owner = entry_harness
    for index, state in enumerate((State.HOME, State.CONFIRM_DIALOG, State.PROGRESS, State.HOME,
                                   State.IN_GAME, State.IN_GAME)):
        tick(state, index / 10)
    assert controller.flow.stage == EntryStage.COMPLETE
    assert calls == [(12, owner, point) for point in ((640, 580), (752, 455), (640, 580))]


def test_live_entry_confirms_followup_then_starts_at_home_without_progress(entry_harness):
    _, tick, clicks, owner = entry_harness
    assert tick(State.CONFIRM_DIALOG, 0, signature=0)
    assert tick(State.CONFIRM_DIALOG, 0.1, signature=0) is None
    assert tick(State.CONFIRM_DIALOG, 0.2, signature=255) is None
    assert tick(State.CONFIRM_DIALOG, 0.3, signature=255)
    assert tick(State.HOME, 0.4) == "已點選開始遊戲"
    assert clicks == [(12, owner, point) for point in ((752, 455), (752, 455), (640, 580))]


@pytest.mark.parametrize("restart", ["soft", "self_relaunch", "watchdog"])
def test_live_entry_resumes_after_update_reconnect_without_progress(entry_harness, monkeypatch, restart):
    controller, tick, clicks, owner = entry_harness
    monitor = controller.monitor
    area = monitor.target[1]
    launches = []

    def launch(cancelled):
        assert not cancelled()
        launches.append(True)
        return True

    monkeypatch.setattr(controller.watchdog.client, "launch", launch, raising=False)
    assert tick(State.HOME, 0) == "已點選開始遊戲"
    assert tick(State.CONFIRM_DIALOG, 0.25)
    monitor.target = None
    if restart != "soft":
        monitor.owner = None
    assert tick(State.PAUSED, 1, focused=False, issue="target_missing") is None
    assert tick(State.PAUSED, 4, focused=False, issue="target_missing") is None
    if restart == "watchdog":
        assert tick(State.PAUSED, 11, focused=False, issue="target_missing") == ClientEvent.LAUNCHED
    recovered_owner = owner if restart == "soft" else (45, ProcessIdentity("game.exe", 2))
    monitor.target = (13, area)
    monitor.owner = recovered_owner
    monkeypatch.setattr(live_entry, "foreground_window", lambda: 13)
    assert tick(State.HOME, 12 if restart == "watchdog" else 4.25) == "已點選開始遊戲"
    assert launches == ([True] if restart == "watchdog" else [])
    assert clicks == [(12, owner, (640, 580)), (12, owner, (752, 455)), (13, recovered_owner, (640, 580))]


def test_preopening_retries_keep_running_without_using_the_postopening_limit(entry_harness):
    _, tick, calls, _ = entry_harness
    for elapsed in (0, 6, 12, 18, 24, 30, 60, 66, 72, 78, 84):
        assert tick(State.HOME, elapsed) == "已點選開始遊戲"
        assert tick(State.CLOSED, elapsed + 0.25) == "已關閉未開服提示"
        assert tick(State.HOME, elapsed + 0.5) is None
        assert tick(State.HOME, elapsed + 5) is None
    assert tick(State.HOME, 90) is None
    assert [point for _, _, point in calls].count((640, 580)) == 11


def test_preopening_retry_rearms_after_a_gap_in_capture(entry_harness):
    _, tick, _, _ = entry_harness
    assert tick(State.HOME, 0) == "已點選開始遊戲"
    assert tick(State.CLOSED, 0.25) == "已關閉未開服提示"
    assert tick(State.HOME, 10) is None
    assert tick(State.HOME, 10.1) == "已點選開始遊戲"
