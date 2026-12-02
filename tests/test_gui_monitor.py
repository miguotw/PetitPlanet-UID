import pytest

pytest.importorskip("PySide6.QtCore")

from petitplanet_zero.fsm import State
from petitplanet_zero.capture.win32 import ClientArea
from petitplanet_zero.gui_monitor import PreviewGate, public_reading
from petitplanet_zero.main import Sample, StateTracking
from petitplanet_zero.ocr import TextHit
from petitplanet_zero.rules import Rule, RuleBook
from petitplanet_zero.vision import Observation


def reading(region: str, text: str) -> Observation:
    return Observation(region, "changed", (TextHit(text, 0.95, ()),), ())


def test_desktop_shows_only_confirmed_public_rule_text():
    rules = RuleBook(
        (Rule(State.READY, "status", frozenset({"已開放"}), None, 0.8),
         Rule(State.AUTH_REQUIRED, "auth", frozenset({"請先登入"}), None, 0.8)),
        frozenset({"status", "auth"}), {}, 15.0,
    )
    public = reading("status", "已開放！")
    ordinary = Sample(None, (public, reading("auth", "任意未匹配文字")))
    sensitive = Sample(None, (public, reading("auth", "請先登入")))
    assert public_reading(ordinary, rules, State.READY) == ("已開放", 0.95)
    assert public_reading(ordinary, rules, State.UNKNOWN) is None
    assert public_reading(sensitive, rules, State.READY) is None
    assert public_reading(Sample(None, (public,)), rules, State.READY) is None


def test_desktop_pause_drops_candidate_without_rearming_ready_notification():
    rules = RuleBook((Rule(State.READY, "status", frozenset({"已開放"}), None, 0.8),),
                     frozenset({"status"}), {State.READY: 2}, 15.0)
    tracking = StateTracking(rules)
    tracking.fsm.start(0)
    sample = Sample(None, (reading("status", "已開放"),))
    assert tracking.observe(sample, 1) is None
    pause = tracking.fsm.pause(2)
    assert pause.state == State.PAUSED and not pause.notify
    assert tracking.observe(sample, 3) is None
    assert tracking.observe(sample, 4).notify
    tracking.fsm.pause(5)
    assert tracking.observe(sample, 6) is None
    assert not tracking.observe(sample, 7).notify


def test_live_layout_requires_consecutive_focused_frames_and_hides_sensitive_evidence():
    gate = PreviewGate()
    target = (17, ClientArea(100, 200, 400, 200, 120))
    rules = RuleBook(
        (Rule(State.READY, "status", frozenset({"已開放"}), None, 0.8),
         Rule(State.AUTH_REQUIRED, "auth", frozenset({"請先登入"}), None, 0.8)),
        frozenset({"status", "auth"}), {}, 15.0,
    )
    public = Observation("status", "changed", (TextHit("已開放！", 0.95, ((40, 20), (120, 60))),), ())
    safe = Sample(None, (public, reading("auth", "")))
    sensitive = Sample(None, (public, reading("auth", "請先登入")))
    assert gate.check(target, True, safe, rules, State.READY, 1) is None
    layout = gate.check(target, True, safe, rules, State.READY, 2)
    assert layout.size == (400, 200) and layout.phrase == "已開放"
    assert layout.bounds == pytest.approx((0.1, 0.1, 0.2, 0.2))
    assert gate.check(target, True, sensitive, rules, State.READY, 3) is None
    assert gate.check(target, True, safe, rules, State.READY, 4) is None
    assert gate.check(target, False, safe, rules, State.READY, 5) is None
    assert gate.check(target, True, safe, rules, State.READY, 6) is None
    assert gate.check(target, True, safe, rules, State.READY, 7) is not None
    assert gate.check(target, True, Sample(None), rules, State.READY, 8) is None
