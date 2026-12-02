from collections import deque
from pathlib import Path

import numpy as np
import pytest

from petitplanet_zero.capture.desktop import CapturedFrame
from petitplanet_zero.capture.win32 import ClientArea
from petitplanet_zero.fsm import State, StateMachine
from petitplanet_zero.main import Monitor, _run
from petitplanet_zero.ocr import TextHit
from petitplanet_zero.rules import load_rules
from petitplanet_zero.vision import Observation, Region, Settings, Template, TemplateHit, Vision


def test_priority_and_consecutive_confirmation():
    fsm = StateMachine()
    assert fsm.start(0).state == State.SEARCHING
    ready = frozenset({State.READY})
    assert fsm.observe(ready, 1) is None
    assert fsm.needs_fresh_frame(1)
    assert fsm.observe(None, 2) is None
    assert fsm.observe(ready, 3) is None
    assert fsm.observe(ready | {State.CLOSED}, 4) is None
    assert fsm.observe(ready, 5) is None
    event = fsm.observe(ready | {State.RATE_LIMIT, State.AUTH_REQUIRED}, 6)
    assert event.state == State.RATE_LIMIT and event.notify
    assert fsm.observe(ready | {State.AUTH_REQUIRED}, 7) is None
    assert fsm.observe(ready | {State.AUTH_REQUIRED}, 8).state == State.AUTH_REQUIRED


def test_opening_notice_is_once_per_run_and_stop_is_terminal():
    fsm = StateMachine()
    ready = frozenset({State.READY})
    fsm.start(0)
    assert fsm.observe(ready, 1) is None
    assert fsm.observe(ready, 2).notify
    assert fsm.observe(ready, 3) is None
    assert fsm.unavailable(4).state == State.PAUSED
    assert fsm.unavailable(5) is None
    assert fsm.observe(ready, 6) is None
    assert not fsm.observe(ready, 7).notify
    assert fsm.stop(8).state == State.STOPPED
    assert fsm.observe(ready, 9) is None
    assert fsm.observe(ready, 10) is None
    fsm.start(11)
    assert fsm.observe(ready, 12) is None
    assert fsm.observe(ready, 13).notify


def test_connection_timeout_needs_fresh_evidence_and_does_not_repeat():
    fsm = StateMachine(connection_timeout=2)
    connecting = frozenset({State.CONNECTING})
    fsm.start(0)
    assert fsm.observe(connecting, 1) is None
    assert fsm.observe(connecting, 2).state == State.CONNECTING
    assert not fsm.needs_fresh_frame(3)
    assert fsm.needs_fresh_frame(4)
    assert fsm.observe(None, 4) is None
    fsm.target_changed(4)
    assert fsm.observe(connecting, 5) is None
    event = fsm.observe(connecting, 6)
    assert event.state == State.TIMEOUT and event.reason == "connection_deadline"
    assert fsm.observe(connecting, 7) is None
    assert fsm.state == State.TIMEOUT


def test_text_and_template_require_fresh_matching_evidence(tmp_path):
    path = tmp_path / "state.yaml"
    path.write_text("rules: [{state: READY, roi: status, text: [伺服器已開放], template: mark}]", encoding="utf-8")
    template = Template("mark", np.ones((3, 3), dtype=np.uint8))
    settings = Settings((Region("status", (0, 0, 1, 1), templates=(template,)),))
    rules = load_rules(path, settings)
    mark = TemplateHit("mark", 0.99, (0, 0, 3, 3))
    assert rules.classify(()) is None
    hit = TextHit("伺服器 已開放！", 0.9, ())
    for text, templates in (((hit,), ()), ((TextHit("開始遊戲", 1, ()),), (mark,)),
                            ((TextHit("伺服器已開放", 0.7, ()),), (mark,))):
        assert rules.classify((Observation("status", "initial", text, templates),)) == frozenset()
    assert rules.classify((Observation("status", "initial", (hit,), (mark,)),)) == {State.READY}
    path.write_text("rules: [{state: READY, roi: status, text: ['開始 遊戲！']}]", encoding="utf-8")
    with pytest.raises(ValueError, match="explicit readiness"):
        load_rules(path, settings)


def test_monitor_applies_all_rule_regions_to_the_same_frame():
    changed = np.full((10, 20, 3), 20, dtype=np.uint8)
    original = changed.copy()
    changed[:, :10] = 60
    target = (1, ClientArea(0, 0, 20, 10, 96))
    frames = deque(CapturedFrame(frame, target) for frame in (original, changed))
    settings = Settings((Region("status", (0, 0, .5, 1)), Region("safety", (.5, 0, .5, 1))))
    monitor = Monitor(frames.popleft, Vision(settings, lambda _: ()), clock=lambda: 0)
    group = frozenset({"status", "safety"})
    assert len(monitor.sample(group=group).observations) == 2
    assert {item.region: item.reason for item in monitor.sample(group=group).observations} == {
        "status": "changed", "safety": "forced",
    }


def test_run_emits_closed_then_ready_once_and_keeps_raw_ocr_out_of_logs(caplog):
    phrases = {1: "開始遊戲", 2: "遊戲尚未開放", 3: "伺服器已開放"}
    frames = deque(np.full((10, 20, 3), value, dtype=np.uint8) for value in (1, 1, 2, 2, 1, 1, 3, 3, 3))
    target = (1, ClientArea(0, 0, 20, 10, 96))
    settings = Settings((Region("mock_status", (0, 0, 1, 1)),))
    rules = load_rules(Path(__file__).resolve().parents[1] / "config" / "states.example.yaml", settings)
    vision = Vision(settings, lambda pixels: (TextHit(phrases[int(pixels[0, 0])], 0.98, ()),))
    monitor = Monitor(lambda: CapturedFrame(frames.popleft(), target), vision)

    with caplog.at_level("INFO"):
        assert _run(monitor, 0.001, len(frames), rules) == 0
    states = [line.split(" to=")[1].split()[0] for line in caplog.messages if line.startswith("state ")]
    assert states == ["SEARCHING", "UNKNOWN", "CLOSED", "UNKNOWN", "READY", "STOPPED"]
    assert caplog.messages.count("notification state=READY") == 1
    assert not any(phrase in caplog.text for phrase in phrases.values())
