"""Guard each individual login input against current focus and target evidence."""

from dataclasses import dataclass, field
from enum import StrEnum
from threading import Event
from typing import Protocol


class Field(StrEnum):
    ACCOUNT = "account"
    PASSWORD = "password"
    SUBMIT = "submit"


class Action(StrEnum):
    FOCUS = "focus"
    REPLACE = "replace"
    TYPE = "type"
    SUBMIT = "submit"


@dataclass(frozen=True)
class Target:
    identity: int
    bounds: tuple[int, int, int, int]


@dataclass(frozen=True)
class InputContext:
    target: Target | None
    foreground: bool
    form_confirmed: bool
    controls: frozenset[Field]
    focus: Field | None = None


@dataclass(frozen=True)
class InputStep:
    action: Action
    field: Field
    character: str = field(default="", repr=False)


class InputPort(Protocol):
    def context(self) -> InputContext: ...

    def dispatch(self, step: InputStep) -> None: ...


class InputInterrupted(Exception):
    """The current attempt lost its authorization to dispatch input."""


class ControlledInput:
    def __init__(self, port: InputPort, stopped: Event, emergency: Event | None = None):
        self.port = port
        self.stopped = stopped
        self.emergency = emergency

    @property
    def stop_requested(self) -> bool:
        return self.stopped.is_set() or (self.emergency is not None and self.emergency.is_set())

    def verify_form(self, target: Target) -> None:
        self._verify(target, frozenset(Field))

    def send(self, target: Target, step: InputStep) -> None:
        context = self._verify(target, frozenset({step.field}))
        if step.action != Action.FOCUS and context.focus != step.field:
            raise InputInterrupted
        if self.stop_requested:
            raise InputInterrupted
        self.port.dispatch(step)

    def _verify(self, target: Target, fields: frozenset[Field]) -> InputContext:
        if self.stop_requested:
            raise InputInterrupted
        context = self.port.context()
        if (context.target != target or not context.foreground or not context.form_confirmed
                or not fields.issubset(context.controls)):
            raise InputInterrupted
        return context
