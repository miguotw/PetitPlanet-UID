from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6.QtWidgets")

from petitplanet_zero.desktop_notifications import DesktopNotifications, winsound
from petitplanet_zero.fsm import State, Transition
from petitplanet_zero.ocr import TextHit
from petitplanet_zero.rules import load_rules
from petitplanet_zero.vision import Observation, load_settings


class Recorder:
    publish = DesktopNotifications.publish
    transition = DesktopNotifications.transition

    def __init__(self):
        self.messages = []

    def _deliver(self, title, message, *, warning=False):
        self.messages.append((title, message, warning))


def test_routes_only_notifying_events_and_never_includes_transition_payload():
    alerts = Recorder()
    alerts.transition(Transition(State.CLOSED, State.READY, "confirmed", False))
    alerts.transition(Transition(State.CLOSED, State.PAUSED, "capture_unavailable", True))
    assert not alerts.messages
    alerts.transition(Transition(State.CLOSED, State.READY, "private-source-payload", True))
    alerts.transition(Transition(State.AUTHENTICATING, State.AUTH_SUCCESS, "private-source-payload", True), simulated=True)
    assert [title for title, _, _ in alerts.messages] == ["偵測到疑似開服", "模擬 · 登入成功"]
    assert "private-source-payload" not in str(alerts.messages)


def test_sound_remains_available_without_a_tray_and_can_be_muted(monkeypatch):
    sounds = []
    errors = []
    monkeypatch.setattr(winsound, "PlaySound", lambda alias, flags: sounds.append((alias, flags)))
    desktop = SimpleNamespace(banner_enabled=True, sound_enabled=True,
                              tray=SimpleNamespace(isSystemTrayAvailable=lambda: False),
                              unavailable=SimpleNamespace(emit=errors.append))
    DesktopNotifications._deliver(desktop, "警告", "訊息", warning=True)
    assert errors and sounds == [("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_SYSTEM)]
    desktop.banner_enabled = desktop.sound_enabled = False
    DesktopNotifications._deliver(desktop, "警告", "訊息", warning=True)
    assert len(sounds) == len(errors) == 1


@pytest.mark.parametrize("text, confidence", [("請完成雙重验證", 0.839), ("请完成雙重驗證", 0.846)])
def test_mock_mfa_ocr_variant_routes_to_manual_handoff(text, confidence):
    config = Path(__file__).resolve().parents[1] / "config"
    rules = load_rules(config / "states.example.yaml", load_settings(config / "roi.example.yaml"))
    observation = Observation("mock_status", "changed", (TextHit(text, confidence, ()),), ())
    assert rules.classify((observation,)) == {State.MFA_REQUIRED}
