from threading import Event

import pytest

from petitplanet_zero.auth.mock import _run_entry
from petitplanet_zero.entry import EntryAction, EntryFlow, EntryFrame, EntryScreen, EntryStage
from petitplanet_zero.input.control import Target


def test_entry_waits_for_opening_and_confirmed_update_before_clicking_again():
    original = Target(1, (0, 0, 800, 600))
    restarted = Target(2, (0, 0, 800, 600))
    frame = EntryFrame(EntryScreen.HOME, original, True)
    sent = []
    flow = EntryFlow(lambda: frame, lambda action, seen: sent.append((action, seen.target)), Event())
    assert flow.tick(start_allowed=False) is None
    assert flow.tick(start_allowed=True) == EntryAction.START_GAME
    for screen in (EntryScreen.OTHER, EntryScreen.PROGRESS, EntryScreen.HOME):
        frame = EntryFrame(screen, original, True)
        assert flow.tick(start_allowed=True) is None

    frame = EntryFrame(EntryScreen.UPDATE_PROMPT, original, True)
    assert flow.tick(start_allowed=True) == EntryAction.CONFIRM_UPDATE
    assert flow.tick(start_allowed=True) is None
    frame = EntryFrame(EntryScreen.OTHER, None, False)
    assert flow.tick(start_allowed=True) is None
    frame = EntryFrame(EntryScreen.HOME, restarted, False)
    assert flow.tick(start_allowed=True) is None
    frame = EntryFrame(EntryScreen.HOME, restarted, True)
    assert flow.tick(start_allowed=True) == EntryAction.START_GAME
    frame = EntryFrame(EntryScreen.IN_GAME, restarted, True)
    assert flow.tick(start_allowed=True) is None
    assert flow.stage == EntryStage.ENTERING
    assert flow.tick(start_allowed=True) is None
    assert flow.stage == EntryStage.COMPLETE
    assert sent == [(EntryAction.START_GAME, original), (EntryAction.CONFIRM_UPDATE, original),
                    (EntryAction.START_GAME, restarted)]


def test_entry_rechecks_focus_before_dispatch_and_honors_stop():
    target = Target(1, (0, 0, 800, 600))
    home = EntryFrame(EntryScreen.HOME, target, True)
    frames = iter((home, EntryFrame(EntryScreen.HOME, target, False), home, home))
    sent = []
    stop = Event()
    flow = EntryFlow(lambda: next(frames), lambda *args: sent.append(args), stop)
    assert flow.tick(start_allowed=True) is None
    assert flow.stage == EntryStage.WAITING
    assert not sent
    assert flow.tick(start_allowed=True) == EntryAction.START_GAME

    stop.set()
    stopped_flow = EntryFlow(lambda: next(frames), lambda *args: sent.append(args), stop)
    assert stopped_flow.tick(start_allowed=True) is None
    assert stopped_flow.stage == EntryStage.STOPPED
    assert sent == [(EntryAction.START_GAME, home)]


def test_closed_notice_dismissal_waits_for_a_new_start_authorization():
    target = Target(1, (0, 0, 800, 600))
    frame = EntryFrame(EntryScreen.CLOSED_NOTICE, target, True)
    sent = []
    flow = EntryFlow(lambda: frame, lambda *args: sent.append(args), Event())
    assert flow.tick(start_allowed=True) == EntryAction.DISMISS_CLOSED
    assert flow.tick(start_allowed=True) is None
    frame = EntryFrame(EntryScreen.HOME, target, True)
    assert flow.tick(start_allowed=True) is None
    assert flow.tick(start_allowed=False) is None
    assert flow.tick(start_allowed=True) == EntryAction.START_GAME


@pytest.mark.parametrize("through_progress", [False, True])
def test_centered_dialog_resumes_at_home_with_or_without_progress(through_progress):
    target = Target(1, (0, 0, 1280, 720))
    frame = EntryFrame(EntryScreen.CONFIRM_DIALOG, target, True, confirmation=(640, 450))
    clicks = []
    flow = EntryFlow(lambda: frame, lambda action, seen: clicks.append((action, seen.confirmation)), Event())

    assert flow.tick(start_allowed=False) is None
    assert flow.tick(start_allowed=True) == EntryAction.CONFIRM_UPDATE
    assert clicks == [(EntryAction.CONFIRM_UPDATE, (640, 450))]
    assert flow.tick(start_allowed=True) is None
    frame = EntryFrame(EntryScreen.OTHER, None, False)
    assert flow.tick(start_allowed=False) is None
    if through_progress:
        frame = EntryFrame(EntryScreen.PROGRESS, target, True)
        assert flow.tick(start_allowed=True) is None
    frame = EntryFrame(EntryScreen.HOME, target, True)
    assert flow.tick(start_allowed=False) == EntryAction.START_GAME
    assert flow.tick(start_allowed=True) is None


def test_followup_dialog_at_same_position_requires_a_stable_visual_change():
    target = Target(1, (0, 0, 1280, 720))
    frame = EntryFrame(EntryScreen.CONFIRM_DIALOG, target, True, (640, 450), 0)
    clicks = []
    flow = EntryFlow(lambda: frame, lambda _, seen: clicks.append(seen.dialog_signature), Event())
    assert flow.tick(start_allowed=True) == EntryAction.CONFIRM_UPDATE
    for signature in (0, 1, 255, 0, 255):
        frame = EntryFrame(EntryScreen.CONFIRM_DIALOG, target, True, (640, 450), signature)
        assert flow.tick(start_allowed=False) is None
    assert flow.tick(start_allowed=False) == EntryAction.CONFIRM_UPDATE
    assert flow.tick(start_allowed=False) is None
    assert clicks == [0, 255]


def test_closed_prompt_after_progress_cancels_immediate_start():
    target = Target(1, (0, 0, 1280, 720))
    frame = EntryFrame(EntryScreen.CONFIRM_DIALOG, target, True, confirmation=(640, 450))
    flow = EntryFlow(lambda: frame, lambda *_: None, Event())
    assert flow.tick(start_allowed=True) == EntryAction.CONFIRM_UPDATE
    frame = EntryFrame(EntryScreen.PROGRESS, target, True)
    assert flow.tick(start_allowed=True) is None
    frame = EntryFrame(EntryScreen.CLOSED_NOTICE, target, True)
    assert flow.tick(start_allowed=True) == EntryAction.DISMISS_CLOSED
    frame = EntryFrame(EntryScreen.HOME, target, True)
    assert flow.tick(start_allowed=True) is None


def test_entry_completes_only_after_two_focused_in_game_frames_from_the_same_target():
    a = Target(1, (0, 0, 1280, 720))
    b = Target(2, (0, 0, 1280, 720))
    frames = iter((EntryFrame(EntryScreen.IN_GAME, a, True), EntryFrame(EntryScreen.IN_GAME, b, True),
                   EntryFrame(EntryScreen.IN_GAME, b, False), EntryFrame(EntryScreen.IN_GAME, b, True),
                   EntryFrame(EntryScreen.IN_GAME, b, True), EntryFrame(EntryScreen.HOME, b, True)))
    flow = EntryFlow(lambda: next(frames), lambda *_: pytest.fail("unexpected input"), Event())
    for _ in range(4):
        assert flow.tick(start_allowed=True) is None
        assert flow.stage == EntryStage.ENTERING
    assert flow.tick(start_allowed=True) is None
    assert flow.stage == EntryStage.COMPLETE
    assert flow.tick(start_allowed=True) is None
    assert flow.stage == EntryStage.COMPLETE


@pytest.mark.parametrize("resume_from,actions", [
    ("login", ["start_game", "confirm_update", "start_game"]),
    ("login-form", ["start_game", "confirm_update", "start_game"]),
    ("login-pending", ["start_game", "confirm_update", "start_game"]),
    ("home", ["start_game", "confirm_update", "start_game"]),
    ("closed", ["dismiss_closed", "start_game", "confirm_update", "start_game"]),
    ("confirm-dialog", ["confirm_update", "start_game"]),
    ("update-prompt", ["confirm_update", "start_game"]),
    ("progress", ["start_game"]),
    ("reconnecting", ["start_game"]),
    ("queue", []),
    ("in-game", []),
])
def test_mock_entry_resumes_from_each_supported_screen(resume_from, actions, caplog):
    class NoWait(Event):
        def wait(self, timeout=None):
            return self.is_set()

    with caplog.at_level("INFO"):
        assert _run_entry(NoWait(), resume_from) == 0
    messages = caplog.messages
    assert [message.removeprefix("entry action=") for message in messages if message.startswith("entry action=")] == actions
    assert sum("submissions=1" in message for message in messages) == int(resume_from in ("login", "login-form"))
    assert messages[-1] == "entry complete, in_game confirmed"
