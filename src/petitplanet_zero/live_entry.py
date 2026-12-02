"""Connect verified desktop captures to the first-version auto-entry flow."""

from collections.abc import Callable
from datetime import UTC, datetime
from math import ceil, floor, isfinite
from random import randint
from threading import Event

from .capture.desktop import FrameUnavailable, WindowCapture
from .capture.win32 import foreground_window
from .client_process import ClientEvent, ClientProcess, ClientWatchdog
from .entry import EntryAction, EntryFlow, EntryFrame, EntryScreen, EntryStage
from .entry_policy import EntryPolicy
from .fsm import OBSERVABLE, State
from .input.control import InputInterrupted, Target
from .input.windows import activate_client, click_client
from .main import Monitor, Sample
from .rules import RuleBook


_SCREENS = {
    State.HOME: EntryScreen.HOME,
    State.CLOSED: EntryScreen.CLOSED_NOTICE,
    State.CONFIRM_DIALOG: EntryScreen.CONFIRM_DIALOG,
    State.PROGRESS: EntryScreen.PROGRESS,
    State.QUEUE: EntryScreen.QUEUE,
    State.IN_GAME: EntryScreen.IN_GAME,
}
_HANDOFF = frozenset({State.AUTH_REQUIRED, State.SESSION_EXPIRED, State.MFA_REQUIRED,
                      State.CAPTCHA_REQUIRED, State.RATE_LIMIT, State.MANUAL_REQUIRED})


class LiveEntry:
    def __init__(self, title: str, executable: str, opening_at: datetime, monitor: Monitor, rules: RuleBook,
                 stop: Event, cancelled: Callable[[], bool], *, wall_clock: Callable[[], datetime] | None = None,
                 policy: EntryPolicy | None = None, random_integer: Callable[[int, int], int] = randint):
        self.title = title
        self.opening_at = opening_at
        self.monitor = monitor
        self.rules = rules
        self.stop = stop
        self.cancelled = cancelled
        self._wall_clock = wall_clock or (lambda: datetime.now(UTC))
        self._policy = policy if policy is not None else EntryPolicy()
        self._random_integer = random_integer
        self.watchdog = ClientWatchdog(ClientProcess(executable), cancelled)
        self.flow = EntryFlow(self._read, self._dispatch, stop)
        self._pending_frame: EntryFrame | None = None
        self._state = State.SEARCHING
        self._owner = None
        self._last_owner = None
        self._next_attempt = 0.0
        self._retry_delay = self._policy.retry_cooldown_ms / 1000
        self._first_start = True
        self._start_delay: tuple[EntryFrame, float] | None = None
        self._post_opening_attempts = 0
        self._rearm_after_dismissal = False
        self._next_focus_request = 0.0
        self._focus_notice_shown = False

    def reset_timers(self) -> None:
        self.watchdog.reset()
        self._start_delay = None
        self._next_focus_request = 0.0
        self._focus_notice_shown = False

    def prepare_foreground(self, capture: WindowCapture, now: float) -> str | None:
        if self.cancelled() or now < self._next_focus_request or self.flow.stage in (
                EntryStage.COMPLETE, EntryStage.INTERVENTION, EntryStage.STOPPED):
            return None
        foreground = foreground_window()
        if self.monitor.target and foreground == self.monitor.target[0]:
            self._focus_notice_shown = False
            return None
        try:
            hwnd, pid, identity = capture.locate_executable_window()
        except (FrameUnavailable, OSError):
            return None
        if foreground == hwnd:
            self._focus_notice_shown = False
            return None
        self._next_focus_request = now + 1.0
        if activate_client(self.title, hwnd, (pid, identity), self.cancelled):
            self._focus_notice_shown = False
            return None
        if not self.cancelled() and not self._focus_notice_shown:
            self._focus_notice_shown = True
            return "Windows 尚未將遊戲切到前景，自動點擊會等候"
        return None

    def tick(self, sample: Sample, state: State, focused: bool, now: float) -> str | None:
        if self.cancelled() or self.flow.stage in (EntryStage.COMPLETE, EntryStage.INTERVENTION):
            return None
        self._state = state
        self._owner = self.monitor.owner
        if self._owner is not None and self._owner != self._last_owner:
            self.flow.client_reconnected()
            self._last_owner = self._owner
            self._start_delay = None
        frame = self._frame(sample, focused)
        self._pending_frame = frame
        opening_reached = self._wall_clock() >= self.opening_at
        within_limit = not opening_reached or self._post_opening_attempts < 5
        retry_allowed = within_limit and now >= self._next_attempt and not self._rearm_after_dismissal
        update_after_start = state == State.CONFIRM_DIALOG and self.flow.stage == EntryStage.STARTED
        self._rearm_after_dismissal = False
        home_ready = self._home_ready(frame, now, retry_allowed)
        previous_stage = self.flow.stage
        action = self.flow.tick(start_allowed=retry_allowed or update_after_start, home_ready=home_ready)
        if self.flow.stage == EntryStage.INTERVENTION:
            self.watchdog.reset()
            return "自動進服已暫停，請處理登入或驗證，並重新開始監測"
        if action == EntryAction.START_GAME:
            self._first_start = False
            self._start_delay = None
            if self.flow.stage == EntryStage.STARTED:
                if opening_reached:
                    self._post_opening_attempts += 1
                self._retry_delay = self._retry_seconds()
                self._next_attempt = now + self._retry_delay
        elif action == EntryAction.DISMISS_CLOSED:
            if previous_stage != EntryStage.STARTED:
                self._retry_delay = self._retry_seconds()
            self._next_attempt = now + self._retry_delay
            self._rearm_after_dismissal = True
        if self.flow.stage == EntryStage.COMPLETE:
            return "已確認進入遊戲，結束本輪自動操作"
        if action is not None:
            self.watchdog.reset()
            return {
                EntryAction.START_GAME: "已點選開始遊戲",
                EntryAction.DISMISS_CLOSED: "已關閉未開服提示",
                EntryAction.CONFIRM_UPDATE: "已點選彈窗的打勾按鈕，等待下一個可辨識的畫面",
            }[action]
        unknown = (focused and sample.issue is None and state == State.UNKNOWN
                   and self.rules.classify(sample.observations) == frozenset())
        updating = self.flow.updating or state == State.PROGRESS
        recovery = self.watchdog.tick(now, self._owner if unknown else None, missing_grace=10.0 if updating else 3.0)
        if recovery in (ClientEvent.TERMINATED, ClientEvent.LAUNCHED) and not updating:
            self.flow = EntryFlow(self._read, self._dispatch, self.stop)
        return recovery

    def _retry_seconds(self) -> float:
        jitter = self._policy.retry_jitter_ms
        offset = self._random_integer(-jitter, jitter) if jitter else 0
        return (self._policy.retry_cooldown_ms + offset) / 1000

    def _home_ready(self, frame: EntryFrame, now: float, retry_allowed: bool) -> bool:
        if (not self._first_start or not self._policy.start_delay_max_ms or not frame.foreground
                or frame.screen != EntryScreen.HOME or not (retry_allowed or self.flow.updating)):
            self._start_delay = None
            return True
        if self._start_delay is None or self._start_delay[0] != frame:
            delay = self._random_integer(0, self._policy.start_delay_max_ms) / 1000
            self._start_delay = (frame, now + delay)
        return now >= self._start_delay[1]

    def _frame(self, sample: Sample, focused: bool) -> EntryFrame:
        if self.monitor.target is None or self.monitor.owner != self._owner or sample.issue:
            return EntryFrame(EntryScreen.OTHER, None, False)
        hwnd, area = self.monitor.target
        target = Target(hwnd, (area.left, area.top, area.width, area.height))
        evidence = self.rules.classify(sample.observations) or frozenset()
        state = next((value for value in OBSERVABLE if value in evidence), State.UNKNOWN)
        if focused and state in _HANDOFF:
            return EntryFrame(EntryScreen.INTERVENTION, target, True)
        progress_after_confirmation = state == State.PROGRESS and self.flow.stage == EntryStage.DIALOG_CONFIRMED
        if state != self._state and not progress_after_confirmation:
            return EntryFrame(EntryScreen.OTHER, target, focused)
        point = None
        signature = None
        bounds = None
        if state in (State.CONFIRM_DIALOG, State.CLOSED):
            button = next((item for item in sample.observations if item.confirmation is not None), None)
            if button is not None:
                point, signature = button.confirmation, button.dialog_signature
                bounds = button.click_bounds
        elif state == State.HOME:
            hits = [hit for item in sample.observations if item.region == "server_action" for hit in item.text
                    if "".join(hit.text.split()) == "開始遊戲" and hit.box]
            if len(hits) == 1:
                xs, ys = zip(*hits[0].box)
                if all(isfinite(value) for value in (*xs, *ys)):
                    left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
                    point = (round((left + right) / 2), round((top + bottom) / 2))
                    # OCR reports floating-point positions. Sample only integer pixels inside its bounds.
                    bounds = (ceil(left), ceil(top), floor(right), floor(bottom))
        screen = _SCREENS.get(state, EntryScreen.OTHER)
        if state in (State.HOME, State.CLOSED, State.CONFIRM_DIALOG) and point is None:
            screen = EntryScreen.OTHER
        return EntryFrame(screen, target, focused, point, signature, bounds)

    def _read(self) -> EntryFrame:
        if self._pending_frame is not None:
            frame, self._pending_frame = self._pending_frame, None
            return frame
        before = foreground_window()
        sample = self.monitor.sample(force=self.rules.regions, group=self.rules.regions)
        focused = bool(self.monitor.target and before == self.monitor.target[0] == foreground_window())
        return self._frame(sample, focused)

    def _dispatch(self, _action: EntryAction, frame: EntryFrame) -> None:
        if self.monitor.target is None or self._owner is None or frame.confirmation is None:
            raise InputInterrupted
        hwnd, area = self.monitor.target
        point = frame.confirmation
        if frame.click_bounds is not None:
            x1, y1, x2, y2 = frame.click_bounds
            if 0 <= x1 < x2 <= area.width and 0 <= y1 < y2 <= area.height:
                dx, dy = (x2 - x1) // 4, (y2 - y1) // 4
                if dx and dy:
                    point = (self._random_integer(x1 + dx, x2 - dx), self._random_integer(y1 + dy, y2 - dy))
        click_client(self.title, hwnd, self._owner, area, point, self.cancelled)
