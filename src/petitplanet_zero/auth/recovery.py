"""Single-owner, frame-driven login and session recovery."""

from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum

from ..fsm import State, Transition
from ..input.control import Action, ControlledInput, Field, InputInterrupted, InputStep, Target
from .config import LoginSettings


class Screen(StrEnum):
    SAFE = "safe"
    UNKNOWN = "unknown"
    AUTH_REQUIRED = "auth_required"
    SESSION_EXPIRED = "session_expired"
    LOGIN_FORM = "login_form"
    WAITING = "waiting"
    SUCCESS = "success"
    TEMPORARY_FAILURE = "temporary_failure"
    BAD_PASSWORD = "bad_password"
    CAPTCHA = "captcha"
    MFA = "mfa"
    RATE_LIMIT = "rate_limit"
    SECURITY_WARNING = "security_warning"


@dataclass(frozen=True)
class AuthFrame:
    screen: Screen
    target: Target | None
    foreground: bool


@dataclass(frozen=True)
class RecoveryPolicy:
    max_attempts: int = 2
    cooldown: float = 5.0
    form_timeout: float = 10.0
    response_timeout: float = 15.0

    def __post_init__(self):
        if type(self.max_attempts) is not int or not 1 <= self.max_attempts <= 10:
            raise ValueError("max_attempts must be in 1–10")
        if not all(type(duration) in (int, float) and 0 < duration <= 3600
                   for duration in (self.cooldown, self.form_timeout, self.response_timeout)):
            raise ValueError("Recovery durations must be positive and finite")


_DEMAND = (Screen.AUTH_REQUIRED, Screen.SESSION_EXPIRED, Screen.LOGIN_FORM)
_INTERVENTION = {
    Screen.BAD_PASSWORD: State.MANUAL_REQUIRED,
    Screen.CAPTCHA: State.CAPTCHA_REQUIRED,
    Screen.MFA: State.MFA_REQUIRED,
    Screen.RATE_LIMIT: State.RATE_LIMIT,
    Screen.SECURITY_WARNING: State.MANUAL_REQUIRED,
}
_LATCHED = frozenset(_INTERVENTION.values())
_IN_PROGRESS = frozenset((State.AUTH_REQUIRED, State.SESSION_EXPIRED, State.LOGIN_FORM,
                          State.CREDENTIAL_INPUT, State.AUTHENTICATING, State.AUTH_FAILED,
                          State.AUTH_COOLDOWN))


class LoginRecovery:
    def __init__(self, login: LoginSettings, inputs: ControlledInput, policy: RecoveryPolicy = RecoveryPolicy()):
        self.login = login
        self.inputs = inputs
        self.policy = policy
        self.state = State.IDLE
        self.sensitive = False
        self.attempts = 0
        self.target: Target | None = None
        self._privacy_target: int | None = None
        self._deadline = 0.0
        self._steps: Iterator[InputStep] | None = None

    def resume(self) -> Transition | None:
        if self.state not in _LATCHED or self.inputs.stop_requested:
            return None
        return self._idle("operator_resumed")

    def stop(self) -> Transition | None:
        self.inputs.stopped.set()
        self._steps = None
        return self._move(State.STOPPED, "stopped")

    def cooldown_remaining(self, now: float) -> float | None:
        if self.state == State.AUTH_COOLDOWN:
            return max(0.0, self._deadline - now)
        return None

    def tick(self, frame: AuthFrame, now: float) -> Transition | None:
        if frame.screen not in (Screen.SAFE, Screen.UNKNOWN):
            self.sensitive = True
            if frame.target is not None:
                self._privacy_target = frame.target.identity
        elif self.state not in _IN_PROGRESS and self._confirm_safe(frame):
            self.sensitive = False
            self._privacy_target = None
        if self.inputs.stop_requested:
            return self.stop()
        if self.state in _LATCHED:
            return None
        if frame.screen in _INTERVENTION:
            return self._intervene(_INTERVENTION[frame.screen], frame.screen.value)
        if not self.login.enabled:
            return self._disabled(frame)
        if self.state == State.AUTH_SUCCESS:
            return self._idle("safe_screen") if frame.screen == Screen.SAFE and frame.target == self.target else None
        if self.state == State.IDLE:
            if frame.screen not in _DEMAND:
                return None
            self.target = frame.target
            self._deadline = now + self.policy.form_timeout
            demanded = State.SESSION_EXPIRED if frame.screen == Screen.SESSION_EXPIRED else State.AUTH_REQUIRED
            return self._move(demanded, "login_needed")
        if self.target is None or frame.target != self.target or not frame.foreground:
            return self._intervene(State.MANUAL_REQUIRED, "target_or_focus_changed")
        if self.state in (State.AUTH_REQUIRED, State.SESSION_EXPIRED):
            if frame.screen == Screen.LOGIN_FORM:
                return self._open_form()
            if now >= self._deadline:
                return self._intervene(State.MANUAL_REQUIRED, "form_unconfirmed")
        elif self.state in (State.LOGIN_FORM, State.CREDENTIAL_INPUT):
            if frame.screen != Screen.LOGIN_FORM:
                return self._intervene(State.MANUAL_REQUIRED, "form_changed")
            return self._enter(now)
        elif self.state == State.AUTHENTICATING:
            if frame.screen == Screen.SUCCESS:
                return self._move(State.AUTH_SUCCESS, "positive_confirmation", notify=True)
            if frame.screen == Screen.TEMPORARY_FAILURE or now >= self._deadline:
                reason = "temporary_failure" if frame.screen == Screen.TEMPORARY_FAILURE else "authentication_deadline"
                self._deadline = now + self.policy.cooldown
                return self._move(State.AUTH_FAILED, reason)
        elif self.state in (State.AUTH_FAILED, State.AUTH_COOLDOWN):
            if frame.screen == Screen.SUCCESS:
                return self._move(State.AUTH_SUCCESS, "positive_confirmation", notify=True)
            if self.state == State.AUTH_FAILED:
                if self.attempts >= self.policy.max_attempts:
                    return self._intervene(State.MANUAL_REQUIRED, "attempt_limit")
                return self._move(State.AUTH_COOLDOWN, "retry_wait")
            if now >= self._deadline:
                if frame.screen == Screen.LOGIN_FORM:
                    return self._open_form()
                self._deadline = now + self.policy.form_timeout
                return self._move(State.AUTH_REQUIRED, "recheck_form")
        return None

    def _disabled(self, frame: AuthFrame) -> Transition | None:
        if frame.screen in _DEMAND and self.state == State.IDLE:
            needed = State.SESSION_EXPIRED if frame.screen == Screen.SESSION_EXPIRED else State.AUTH_REQUIRED
            return self._move(needed, "manual_login", notify=True)
        if self._confirm_safe(frame):
            self.sensitive = False
            self._privacy_target = None
            return self._idle("safe_screen")
        return None

    def _confirm_safe(self, frame: AuthFrame) -> bool:
        return (frame.screen == Screen.SAFE and frame.foreground and frame.target is not None
                and (self._privacy_target is None or frame.target.identity == self._privacy_target))

    def _open_form(self) -> Transition | None:
        try:
            assert self.target is not None
            self.inputs.verify_form(self.target)
        except Exception:
            if self.inputs.stop_requested:
                return self.stop()
            return self._intervene(State.MANUAL_REQUIRED, "form_unconfirmed")
        self._steps = self._entry_steps()
        return self._move(State.LOGIN_FORM, "verified_form")

    def _enter(self, now: float) -> Transition | None:
        if self.state == State.LOGIN_FORM:
            return self._move(State.CREDENTIAL_INPUT, "entry_started")
        if self._steps is None:
            return self._intervene(State.MANUAL_REQUIRED, "entry_interrupted")
        try:
            assert self.target is not None
            step = next(self._steps)
            self.inputs.send(self.target, step)
        except (InputInterrupted, StopIteration):
            if self.inputs.stop_requested:
                return self.stop()
            return self._intervene(State.MANUAL_REQUIRED, "entry_interrupted")
        except Exception:
            return self._intervene(State.MANUAL_REQUIRED, "input_error")
        if step.action == Action.SUBMIT:
            self._steps = None
            self.attempts += 1
            self._deadline = now + self.policy.response_timeout
            return self._move(State.AUTHENTICATING, "submitted")
        return None

    def _entry_steps(self) -> Iterator[InputStep]:
        for field, value in ((Field.ACCOUNT, self.login.account), (Field.PASSWORD, self.login.password)):
            yield InputStep(Action.FOCUS, field)
            yield InputStep(Action.REPLACE, field)
            for character in value:
                yield InputStep(Action.TYPE, field, character)
        yield InputStep(Action.FOCUS, Field.SUBMIT)
        yield InputStep(Action.SUBMIT, Field.SUBMIT)

    def _intervene(self, state: State, reason: str) -> Transition | None:
        self._steps = None
        return self._move(state, reason, notify=True)

    def _idle(self, reason: str) -> Transition | None:
        self.attempts = 0
        self.target = None
        self._steps = None
        return self._move(State.IDLE, reason)

    def _move(self, state: State, reason: str, notify: bool = False) -> Transition | None:
        if self.state == state:
            return None
        event = Transition(self.state, state, reason, notify)
        self.state = state
        return event
