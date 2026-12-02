"""Run desktop monitoring outside the Qt interface thread."""

from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Event
from time import monotonic

from mss import MSS
from PySide6.QtCore import QThread, Signal
from yaml import YAMLError

from .capture.desktop import MSSBackend, WindowCapture
from .capture.win32 import ClientArea, foreground_window
from .fsm import State
from .entry import EntryStage
from .entry_policy import EntryPolicy
from .live_entry import LiveEntry
from .main import Monitor, Sample, StateTracking
from .ocr import TraditionalChineseOCR
from .rules import RuleBook, load_rules
from .vision import Observation, Vision, load_settings


_PUBLIC_STATES = frozenset({State.CLOSED, State.MAINTENANCE, State.READY,
                            State.CONNECTING, State.TIMEOUT, State.QUEUE})


def _public_match(sample: Sample, rules: RuleBook, state: State) -> tuple[str, Observation] | None:
    evidence = rules.classify(sample.observations)
    if evidence and State.CLOSED in evidence:
        evidence = evidence - {State.CONFIRM_DIALOG}
    if state not in _PUBLIC_STATES or not evidence or not evidence <= _PUBLIC_STATES:
        return None
    for rule in rules.rules:
        if rule.state != state or not rule.text:
            continue
        for observation in sample.observations:
            if observation.region == rule.region and rule.matches(observation):
                phrase = rule.matched_text(observation)
                if phrase is not None:
                    return phrase, observation
    return None


def public_reading(sample: Sample, rules: RuleBook, state: State) -> tuple[str, float] | None:
    match = _public_match(sample, rules, state)
    if match is None:
        return None
    phrase, observation = match
    return phrase, min(hit.confidence for hit in observation.text)


@dataclass(frozen=True)
class PreviewLayout:
    """Reconstruct public status in client coordinates without sharing screenshot pixels."""

    hwnd: int
    size: tuple[int, int]
    bounds: tuple[float, float, float, float]
    phrase: str
    sampled_at: float


class PreviewGate:
    def __init__(self):
        self._candidate: tuple[int, ClientArea, State] | None = None

    def reset(self) -> None:
        self._candidate = None

    def check(self, target: tuple[int, ClientArea] | None, focused: bool, sample: Sample,
              rules: RuleBook, state: State, now: float) -> PreviewLayout | None:
        match = _public_match(sample, rules, state) if target is not None and focused and not sample.issue else None
        if target is None or match is None:
            self.reset()
            return None
        hwnd, area = target
        phrase, observation = match
        points = [point for hit in observation.text for point in hit.box]
        if not points:
            self.reset()
            return None
        left = max(0, min(x for x, _ in points)) / area.width
        top = max(0, min(y for _, y in points)) / area.height
        right = min(area.width, max(x for x, _ in points)) / area.width
        bottom = min(area.height, max(y for _, y in points)) / area.height
        if left >= right or top >= bottom:
            self.reset()
            return None
        candidate = (*target, state)
        confirmed = candidate == self._candidate and not sample.target_changed
        self._candidate = candidate
        if not confirmed:
            return None
        return PreviewLayout(hwnd, (area.width, area.height), (left, top, right - left, bottom - top), phrase, now)


@dataclass(frozen=True)
class MonitorUpdate:
    state: State
    capture_ms: float | None = None
    recognition_ms: float | None = None
    fps: float | None = None
    reading: tuple[str, float] | None = None
    issue: str | None = None
    preview: PreviewLayout | None = None
    progress: float | None = None


class MonitorThread(QThread):
    update = Signal(object)
    transition = Signal(object)
    pause_changed = Signal(bool)
    failed = Signal(str)
    activity = Signal(str)
    completed = Signal()

    def __init__(self, title: str, roi_path: Path, states_path: Path, parent=None,
                 *, executable: str, opening_at: datetime, entry_policy: EntryPolicy,
                 preview: bool = False, emergency: Event | None = None):
        super().__init__(parent)
        self.title = title
        self.executable = executable
        self.roi_path = roi_path
        self.states_path = states_path
        self.preview = preview
        self.opening_at = opening_at
        self.entry_policy = entry_policy
        self._emergency = emergency
        self._commands: Queue[bool] = Queue()
        self._stopped = Event()
        self._input_paused = Event()

    def request_pause(self, paused: bool) -> None:
        if paused:
            self._input_paused.set()
        self._commands.put(paused)

    def request_stop(self) -> None:
        self._stopped.set()
        self._commands.put(False)

    def _stop_requested(self) -> bool:
        return self._stopped.is_set() or (self._emergency is not None and self._emergency.is_set())

    def _input_cancelled(self) -> bool:
        return self._stop_requested() or self._input_paused.is_set()

    def run(self) -> None:
        try:
            settings = load_settings(self.roi_path)
            rules = load_rules(self.states_path, settings)
        except (OSError, UnicodeError, ValueError, YAMLError):
            if not self._stop_requested():
                self.failed.emit("無法載入 ROI 或狀態規則。請檢查 YAML 路徑及內容。")
            return
        tracking = StateTracking(rules)
        self._emit(tracking.fsm.start(monotonic()))
        try:
            if not self._stop_requested():
                recognize = TraditionalChineseOCR() if any(region.ocr for region in settings.regions) else lambda _: ()
                with MSS() as session:
                    capture = WindowCapture(self.title, None, MSSBackend(session), executable=self.executable)
                    monitor = Monitor(capture.read, Vision(settings, recognize))
                    if not any(rule.state == State.IN_GAME for rule in rules.rules):
                        self.activity.emit("目前設定尚無遊戲內辨識規則，無法自動確認已進入遊戲")
                    live = LiveEntry(self.title, self.executable, self.opening_at, monitor, rules,
                                     self._stopped, self._input_cancelled, policy=self.entry_policy)
                    if self._monitor(capture, monitor, tracking, settings.interval, live):
                        self.completed.emit()
                        return
        except Exception as error:
            if not self._stop_requested():
                self._emit(tracking.fsm.fail(monotonic()))
                # Exception messages can contain local paths, capture data, or OCR text.
                code = getattr(error, "winerror", None) if isinstance(error, OSError) else None
                reason = f"{type(error).__name__}，Win32 {code}" if type(code) is int else type(error).__name__
                self.failed.emit(f"監測執行時發生錯誤（{reason}），已中止。")
                return
        self._emit(tracking.fsm.stop(monotonic()))

    def _emit(self, event) -> None:
        if event is not None:
            self.transition.emit(event)

    def _monitor(self, capture: WindowCapture, monitor: Monitor, tracking: StateTracking,
                 interval: float, live: LiveEntry) -> bool:
        deadline = monotonic()
        paused = False
        frames: deque[float] = deque(maxlen=20)
        reading = None
        progress = None
        recognition_ms = None
        preview_gate = PreviewGate()
        while not self._stop_requested():
            try:
                next_pause = self._commands.get(timeout=None if paused else max(0.0, deadline - monotonic()))
            except Empty:
                next_pause = None
            if self._stop_requested():
                break
            if next_pause is not None:
                paused = next_pause
                now = monotonic()
                if paused:
                    self._emit(tracking.fsm.pause(now))
                else:
                    monitor.vision.reset()
                    deadline = now
                    self._input_paused.clear()
                live.reset_timers()
                frames.clear()
                preview_gate.reset()
                reading = None
                progress = None
                recognition_ms = None
                self.pause_changed.emit(paused)
                continue

            started = monotonic()
            message = live.prepare_foreground(capture, started)
            if message:
                self.activity.emit(message)
            foreground = foreground_window()
            sample = tracking.sample(monitor, started, fresh=bool(monitor.target and foreground == monitor.target[0]))
            if self._stop_requested():
                break
            now = monotonic()
            self._emit(tracking.observe(sample, now))
            state = tracking.fsm.state
            focused = bool(monitor.target and foreground == monitor.target[0] == foreground_window())
            message = live.tick(sample, state, focused, now)
            if message:
                self.activity.emit(message)
            if live.flow.stage == EntryStage.COMPLETE:
                return True
            if sample.issue or sample.target_changed:
                frames.clear()
                reading = None
                recognition_ms = None
            if sample.issue is None:
                frames.append(started)
            if sample.recognition_ms is not None:
                recognition_ms = sample.recognition_ms
            if state not in _PUBLIC_STATES:
                reading = None
            elif sample.observations:
                reading = public_reading(sample, tracking.rules, state)
            if sample.issue or state != State.PROGRESS:
                progress = None
            elif sample.observations:
                progress = next((item.progress for item in sample.observations if item.progress is not None), None)
            fps = (len(frames) - 1) / (frames[-1] - frames[0]) if len(frames) > 1 else None
            preview = None
            if self.preview:
                preview = preview_gate.check(monitor.target, focused, sample, tracking.rules, state, now)
            self.update.emit(MonitorUpdate(state, None if sample.issue else sample.capture_ms,
                                           recognition_ms, fps, reading, sample.issue, preview, progress))
            # Keep the configured cadence and skip deadlines missed during inference.
            deadline += interval
            if deadline < now:
                deadline += (int((now - deadline) / interval) + 1) * interval
        return False
