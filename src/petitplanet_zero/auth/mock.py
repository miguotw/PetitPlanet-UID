"""Exercise the login controller using a synthetic client in the same process."""

import argparse
import logging
from collections.abc import Iterable
from io import StringIO
from threading import Event
from time import monotonic

from ..entry import EntryAction, EntryFlow, EntryFrame, EntryScreen, EntryStage
from ..fsm import State, Transition
from ..input.control import Action, ControlledInput, Field, InputContext, InputInterrupted, InputStep, Target
from ..input.hotkey import GlobalStopHotkey
from .config import load_login
from .recovery import AuthFrame, LoginRecovery, RecoveryPolicy, Screen


SCENARIOS = {
    "startup": (Screen.AUTH_REQUIRED, (Screen.SUCCESS,), State.AUTH_SUCCESS),
    "expired": (Screen.SESSION_EXPIRED, (Screen.SUCCESS,), State.AUTH_SUCCESS),
    "retry": (Screen.SESSION_EXPIRED, (Screen.TEMPORARY_FAILURE, Screen.SUCCESS), State.AUTH_SUCCESS),
    "mfa": (Screen.AUTH_REQUIRED, (Screen.MFA,), State.MFA_REQUIRED),
}


class MockClient:
    def __init__(self, stopped: Event, initial: Screen, outcomes: Iterable[Screen], *, emergency: Event | None = None):
        self.stopped = stopped
        self.emergency = emergency
        self.screen = initial
        self.target = Target(1, (0, 0, 800, 600))
        self.foreground = True
        self.focus = None
        self.controls = frozenset(Field)
        self.actions: list[tuple[Action, Field]] = []
        self.submissions = 0
        self._outcomes = iter(outcomes)
        self._response = Screen.WAITING

    def frame(self) -> AuthFrame:
        frame = AuthFrame(self.screen, self.target, self.foreground)
        if self.screen in (Screen.AUTH_REQUIRED, Screen.SESSION_EXPIRED, Screen.TEMPORARY_FAILURE):
            self.screen = Screen.LOGIN_FORM
        elif self.screen == Screen.WAITING:
            self.screen = self._response
        elif self.screen == Screen.SUCCESS:
            self.screen = Screen.SAFE
        return frame

    def context(self) -> InputContext:
        return InputContext(self.target, self.foreground, self.screen == Screen.LOGIN_FORM,
                            self.controls, self.focus)

    def dispatch(self, step: InputStep) -> None:
        if self.stopped.is_set() or (self.emergency is not None and self.emergency.is_set()):
            raise InputInterrupted
        self.actions.append((step.action, step.field))
        if step.action == Action.FOCUS:
            self.focus = step.field
        elif step.action == Action.SUBMIT:
            self.submissions += 1
            self.focus = None
            self.screen = Screen.WAITING
            self._response = next(self._outcomes, Screen.WAITING)


def _log(event: Transition | None) -> None:
    if event:
        logging.info("auth from=%s to=%s reason=%s", event.previous, event.state, event.reason)
        if event.notify:
            logging.info("notification state=%s", event.state)


def create_simulation(scenario: str, stop: Event, policy: RecoveryPolicy, *,
                      emergency: Event | None = None) -> tuple[MockClient, LoginRecovery]:
    initial, outcomes, _ = SCENARIOS[scenario]
    settings = load_login(stream=StringIO(
        "AUTO_LOGIN_ENABLED=true\nPETITPLANET_ACCOUNT=demo\nPETITPLANET_PASSWORD=example\n"
    ))
    client = MockClient(stop, initial, outcomes, emergency=emergency)
    return client, LoginRecovery(settings, ControlledInput(client, stop, emergency), policy)


def _run_login(scenario: str, stop: Event, *, initial: Screen | None = None) -> int:
    mock, recovery = create_simulation(scenario, stop, RecoveryPolicy(cooldown=0.35))
    if initial is not None:
        mock.screen = initial
    expected = SCENARIOS[scenario][2]
    try:
        for _ in range(200):
            if stop.is_set():
                break
            _log(recovery.tick(mock.frame(), monotonic()))
            if recovery.state == expected:
                logging.info("Scenario complete, submissions=%d", mock.submissions)
                return 0
            stop.wait(0.06)
    except KeyboardInterrupt:
        stop.set()
    if stop.is_set():
        _log(recovery.stop())
        return 0
    logging.error("Scenario did not reach the expected state")
    return 1


_ENTRY_SCREENS = {
    "login": EntryScreen.HOME,
    "login-form": EntryScreen.HOME,
    "login-pending": EntryScreen.OTHER,
    "home": EntryScreen.HOME,
    "closed": EntryScreen.CLOSED_NOTICE,
    "confirm-dialog": EntryScreen.CONFIRM_DIALOG,
    "update-prompt": EntryScreen.UPDATE_PROMPT,
    "progress": EntryScreen.PROGRESS,
    "reconnecting": EntryScreen.OTHER,
    "queue": EntryScreen.QUEUE,
    "in-game": EntryScreen.IN_GAME,
}


def _run_entry(stop: Event, resume_from: str) -> int:
    if resume_from in ("login", "login-form"):
        initial = Screen.LOGIN_FORM if resume_from == "login-form" else None
        if _run_login("startup", stop, initial=initial):
            return 1
    original = Target(1, (0, 0, 800, 600))
    restarted = Target(2, (0, 0, 800, 600))
    target = None if resume_from == "reconnecting" else original
    frame = EntryFrame(_ENTRY_SCREENS[resume_from], target, target is not None,
                       confirmation=(400, 500) if resume_from == "confirm-dialog" else None)
    needs_update = resume_from in ("login", "login-form", "login-pending", "home", "closed", "update-prompt")

    def dispatch(action: EntryAction, observation: EntryFrame) -> None:
        nonlocal frame, needs_update
        target = observation.target
        if frame != observation or target is None or stop.is_set():
            raise InputInterrupted
        logging.info("entry action=%s", action.value)
        if action == EntryAction.CONFIRM_UPDATE:
            needs_update = False
            frame = EntryFrame(EntryScreen.PROGRESS, target, True)
        elif action == EntryAction.DISMISS_CLOSED:
            frame = EntryFrame(EntryScreen.HOME, target, True)
        elif needs_update:
            frame = EntryFrame(EntryScreen.UPDATE_PROMPT, target, True)
        else:
            frame = EntryFrame(EntryScreen.QUEUE, target, True)

    flow = EntryFlow(lambda: frame, dispatch, stop)
    for index in range(16):
        before = frame
        flow.tick(start_allowed=index > 0 or resume_from != "closed")
        if before.screen in (EntryScreen.PROGRESS, EntryScreen.OTHER):
            frame = EntryFrame(EntryScreen.HOME, restarted, True)
        elif before.screen == EntryScreen.QUEUE:
            frame = EntryFrame(EntryScreen.IN_GAME, before.target, True)
        if flow.stage == EntryStage.COMPLETE:
            logging.info("entry complete, in_game confirmed")
            return 0
        if flow.stage == EntryStage.STOPPED:
            return 0
        stop.wait(0.06)
    logging.error("Mock entry did not reach the in-game screen")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", default="startup", choices=(*SCENARIOS, "entry"))
    parser.add_argument("--resume-from", choices=_ENTRY_SCREENS, help="starting screen for the entry scenario")
    args = parser.parse_args()
    if args.resume_from and args.scenario != "entry":
        parser.error("--resume-from requires --scenario entry")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    stop = Event()
    with GlobalStopHotkey(stop):
        try:
            return _run_entry(stop, args.resume_from or "login") if args.scenario == "entry" else _run_login(
                args.scenario, stop
            )
        except KeyboardInterrupt:
            stop.set()
            logging.info("Stopped")
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
