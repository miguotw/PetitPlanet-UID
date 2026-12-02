"""Run the entry sequence using verified screen observations and guarded input."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from threading import Event

from .input.control import InputInterrupted, Target


class EntryScreen(StrEnum):
    HOME = "home"
    CLOSED_NOTICE = "closed_notice"
    CONFIRM_DIALOG = "confirm_dialog"
    UPDATE_PROMPT = "update_prompt"
    AUTH_REQUIRED = "auth_required"
    PROGRESS = "progress"
    QUEUE = "queue"
    IN_GAME = "in_game"
    OTHER = "other"
    INTERVENTION = "intervention"


class EntryAction(StrEnum):
    START_GAME = "start_game"
    DISMISS_CLOSED = "dismiss_closed"
    CONFIRM_UPDATE = "confirm_update"


class EntryStage(StrEnum):
    WAITING = "waiting"
    STARTED = "started"
    CLOSED_DISMISSED = "closed_dismissed"
    DIALOG_CONFIRMED = "dialog_confirmed"
    UPDATING = "updating"
    ENTERING = "entering"
    COMPLETE = "complete"
    INTERVENTION = "intervention"
    STOPPED = "stopped"


@dataclass(frozen=True)
class EntryFrame:
    screen: EntryScreen
    target: Target | None
    foreground: bool
    confirmation: tuple[int, int] | None = None
    dialog_signature: int | None = None
    click_bounds: tuple[int, int, int, int] | None = None


def _same_dialog(first: EntryFrame, second: EntryFrame) -> bool:
    if first.target is None or second.target is None or first.target.identity != second.target.identity:
        return False
    if first.screen != second.screen:
        return False
    if first.confirmation is not None and second.confirmation is not None:
        first_size = first.target.bounds[2:]
        second_size = second.target.bounds[2:]
        if any(abs(a / size_a - b / size_b) > 0.005 for a, b, size_a, size_b in
               zip(first.confirmation, second.confirmation, first_size, second_size)):
            return False
    return (first.dialog_signature is None or second.dialog_signature is None
            or (first.dialog_signature ^ second.dialog_signature).bit_count() <= 4)


class EntryFlow:
    def __init__(self, read: Callable[[], EntryFrame], dispatch: Callable[[EntryAction, EntryFrame], None],
                 stop: Event):
        self.read = read
        self.dispatch = dispatch
        self.stop = stop
        self.stage = EntryStage.WAITING
        self._in_game_candidate: Target | None = None
        self._await_rearm = False
        self._last_dialog: EntryFrame | None = None
        self._next_dialog: EntryFrame | None = None

    @property
    def updating(self) -> bool:
        return self.stage in (EntryStage.DIALOG_CONFIRMED, EntryStage.UPDATING)

    def client_reconnected(self) -> None:
        self._last_dialog = None
        self._next_dialog = None

    def tick(self, *, start_allowed: bool, home_ready: bool = True) -> EntryAction | None:
        if self.stage in (EntryStage.COMPLETE, EntryStage.INTERVENTION, EntryStage.STOPPED):
            return None
        if self.stop.is_set():
            self.stage = EntryStage.STOPPED
            return None
        if not start_allowed:
            self._await_rearm = False

        frame = self.read()
        if not frame.foreground or frame.screen not in (EntryScreen.CONFIRM_DIALOG, EntryScreen.UPDATE_PROMPT):
            self._next_dialog = None
        if frame.screen != EntryScreen.IN_GAME or frame.target is None or not frame.foreground:
            self._in_game_candidate = None
        if frame.screen in (EntryScreen.INTERVENTION, EntryScreen.AUTH_REQUIRED):
            self.stage = EntryStage.INTERVENTION
            return None
        if frame.target is not None and frame.foreground:
            if frame.screen == EntryScreen.IN_GAME:
                self.stage = (EntryStage.COMPLETE if frame.target == self._in_game_candidate
                              else EntryStage.ENTERING)
                self._in_game_candidate = frame.target
                return None
            if frame.screen == EntryScreen.QUEUE:
                self._last_dialog = None
                self.stage = EntryStage.ENTERING
                return None
            if frame.screen == EntryScreen.CLOSED_NOTICE and self.stage != EntryStage.CLOSED_DISMISSED:
                action = self._send(frame, EntryAction.DISMISS_CLOSED, EntryStage.CLOSED_DISMISSED)
                if action is not None:
                    self._last_dialog = None
                    self._await_rearm = start_allowed
                return action
        if frame.target is None or not frame.foreground:
            return None

        if frame.screen == EntryScreen.PROGRESS and (self.updating or self.stage == EntryStage.WAITING):
            self.stage = EntryStage.UPDATING
            self._last_dialog = None
        elif frame.screen == EntryScreen.HOME and home_ready:
            if self.updating:
                action = self._send(frame, EntryAction.START_GAME, EntryStage.ENTERING)
                if action is not None:
                    self._last_dialog = None
                return action
            if (self.stage in (EntryStage.WAITING, EntryStage.CLOSED_DISMISSED)
                    and start_allowed and not self._await_rearm):
                return self._send(frame, EntryAction.START_GAME, EntryStage.STARTED)
        elif (frame.screen == EntryScreen.UPDATE_PROMPT or
              (frame.screen == EntryScreen.CONFIRM_DIALOG and frame.confirmation is not None)):
            if self.updating or self.stage == EntryStage.ENTERING or (
                    self.stage in (EntryStage.WAITING, EntryStage.STARTED)
                    and (start_allowed or frame.screen == EntryScreen.UPDATE_PROMPT)):
                return self._confirm(frame)
        return None

    def _confirm(self, frame: EntryFrame) -> EntryAction | None:
        if self._last_dialog is not None:
            if _same_dialog(frame, self._last_dialog):
                self._next_dialog = None
                return None
            if self._next_dialog is None or not _same_dialog(frame, self._next_dialog):
                self._next_dialog = frame
                return None
        action = self._send(frame, EntryAction.CONFIRM_UPDATE, EntryStage.DIALOG_CONFIRMED)
        self._next_dialog = None
        if action is not None:
            self._last_dialog = frame
        return action

    def _send(self, frame: EntryFrame, action: EntryAction, next_stage: EntryStage) -> EntryAction | None:
        assert frame.target is not None
        try:
            current = self.read()
            if current.screen in (EntryScreen.INTERVENTION, EntryScreen.AUTH_REQUIRED):
                self.stage = EntryStage.INTERVENTION
                return None
            if self.stop.is_set():
                raise InputInterrupted
            if (not current.foreground or current.target != frame.target or current.screen != frame.screen
                    or current.confirmation != frame.confirmation):
                return None
            if action == EntryAction.CONFIRM_UPDATE and not _same_dialog(current, frame):
                return None
            self.dispatch(action, current)
        except InputInterrupted:
            self.stage = EntryStage.STOPPED if self.stop.is_set() else EntryStage.INTERVENTION
            return None
        self.stage = next_stage
        return action
