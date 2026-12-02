"""Monitoring state transitions over semantic evidence from a single frame."""

from dataclasses import dataclass
from enum import StrEnum


class State(StrEnum):
    IDLE = "IDLE"
    SEARCHING = "SEARCHING"
    CLOSED = "CLOSED"
    MAINTENANCE = "MAINTENANCE"
    READY = "READY"
    HOME = "HOME"
    CONFIRM_DIALOG = "CONFIRM_DIALOG"
    CONNECTING = "CONNECTING"
    PROGRESS = "PROGRESS"
    TIMEOUT = "TIMEOUT"
    RATE_LIMIT = "RATE_LIMIT"
    QUEUE = "QUEUE"
    CHARACTER_CREATION = "CHARACTER_CREATION"
    IN_GAME = "IN_GAME"
    UNKNOWN = "UNKNOWN"
    ERROR = "ERROR"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    SESSION_EXPIRED = "SESSION_EXPIRED"
    LOGIN_FORM = "LOGIN_FORM"
    CREDENTIAL_INPUT = "CREDENTIAL_INPUT"
    AUTHENTICATING = "AUTHENTICATING"
    AUTH_SUCCESS = "AUTH_SUCCESS"
    AUTH_FAILED = "AUTH_FAILED"
    AUTH_COOLDOWN = "AUTH_COOLDOWN"
    CAPTCHA_REQUIRED = "CAPTCHA_REQUIRED"
    MFA_REQUIRED = "MFA_REQUIRED"
    MANUAL_REQUIRED = "MANUAL_REQUIRED"


_URGENT = (State.RATE_LIMIT, State.MANUAL_REQUIRED, State.CAPTCHA_REQUIRED, State.MFA_REQUIRED)
OBSERVABLE = (*_URGENT, State.SESSION_EXPIRED, State.AUTH_REQUIRED, State.TIMEOUT,
              State.QUEUE, State.CHARACTER_CREATION, State.IN_GAME, State.MAINTENANCE,
              State.CLOSED, State.CONFIRM_DIALOG, State.CONNECTING, State.PROGRESS, State.READY, State.HOME)
_NOTIFY = frozenset((*_URGENT, State.SESSION_EXPIRED, State.AUTH_REQUIRED, State.TIMEOUT,
                     State.READY, State.QUEUE, State.PAUSED, State.ERROR))


@dataclass(frozen=True)
class Transition:
    previous: State
    state: State
    reason: str
    notify: bool


class StateMachine:
    def __init__(self, confirmations: dict[State, int] | None = None, connection_timeout: float = 15.0):
        self.confirmations = {state: 1 for state in _URGENT}
        self.confirmations.update(confirmations or {})
        self.connection_timeout = connection_timeout
        self.state = State.IDLE
        self._candidate: State | None = None
        self._count = 0
        self._connecting_since: float | None = None
        self._ready_notified = False

    def needs_fresh_frame(self, now: float) -> bool:
        return self._candidate is not None or self._connection_due(now)

    def _connection_due(self, now: float) -> bool:
        return self._connecting_since is not None and now - self._connecting_since >= self.connection_timeout

    def break_confirmation(self) -> None:
        self._candidate = None
        self._count = 0

    def target_changed(self, now: float) -> None:
        self.break_confirmation()
        if self.state == State.CONNECTING:
            self._connecting_since = now

    def start(self, now: float) -> Transition | None:
        if self.state not in (State.IDLE, State.STOPPED, State.ERROR):
            return None
        self._ready_notified = False
        return self._transition(State.SEARCHING, "started", now)

    def stop(self, now: float) -> Transition | None:
        return self._transition(State.STOPPED, "stopped", now)

    def pause(self, now: float) -> Transition | None:
        if self.state in (State.IDLE, State.STOPPED, State.ERROR):
            return None
        self.break_confirmation()
        return self._transition(State.PAUSED, "user_paused", now)

    def fail(self, now: float) -> Transition | None:
        if self.state == State.STOPPED:
            return None
        return self._transition(State.ERROR, "monitor_error", now)

    def unavailable(self, now: float) -> Transition | None:
        self.break_confirmation()
        if self.state in (State.IDLE, State.SEARCHING, State.STOPPED, State.ERROR):
            return None
        return self._transition(State.PAUSED, "capture_unavailable", now)

    def observe(self, evidence: frozenset[State] | None, now: float) -> Transition | None:
        if evidence is None:
            self.break_confirmation()
            return None
        if self.state in (State.IDLE, State.STOPPED, State.ERROR):
            return None
        choice = next((state for state in OBSERVABLE if state in evidence), State.UNKNOWN)
        reason = "confirmed" if choice != State.UNKNOWN else "unrecognized"
        if choice == State.CONNECTING and self._connection_due(now):
            return self._transition(State.TIMEOUT, "connection_deadline", now)
        if self.state == State.TIMEOUT and choice == State.CONNECTING:
            # The same connection screen must clear before starting another timeout.
            self.break_confirmation()
            return None
        if choice == self.state:
            self.break_confirmation()
            return None
        if choice != self._candidate:
            self._candidate = choice
            self._count = 0
        self._count += 1
        if self._count < self.confirmations.get(choice, 2):
            return None
        return self._transition(choice, reason, now)

    def _transition(self, state: State, reason: str, now: float) -> Transition | None:
        if state == self.state:
            return None
        notify = reason != "user_paused" and state in _NOTIFY and (state != State.READY or not self._ready_notified)
        if state == State.READY:
            self._ready_notified = True
        event = Transition(self.state, state, reason, notify)
        self.state = state
        self._connecting_since = now if state == State.CONNECTING else None
        self.break_confirmation()
        return event
