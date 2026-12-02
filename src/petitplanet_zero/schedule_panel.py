"""Show the planned times and emit an in-app start request once armed."""

from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import QTimer, Signal, Slot
from PySide6.QtWidgets import QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
from yaml import YAMLError

from .schedule import Schedule, ScheduledStart, load_schedule


_UNARMED = "排程未啟用"
_PAST = "監測時間已過，可手動開始"


class SchedulePanel(QFrame):
    arm_requested = Signal()
    start_due = Signal()
    armed_changed = Signal()
    activity = Signal(str)

    def __init__(self, path: Path, parent=None):
        super().__init__(parent, objectName="metrics")
        self._schedule: Schedule | None = None
        self._path = path
        self._start = ScheduledStart()
        self._active = False
        self.monitor_time = QLabel()
        self.opening_time = QLabel()
        self.zone = QLabel()
        self.countdown = QLabel(objectName="scheduleCountdown")
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.load_button = QPushButton("載入排程")
        self.arm_button = QPushButton("啟用排程")
        self.cancel_button = QPushButton("取消排程")
        self.load_button.clicked.connect(self._choose_file)
        self.arm_button.clicked.connect(self.arm_requested)
        self.cancel_button.clicked.connect(lambda: self.cancel())
        self._build_layout()
        self.load_profile(path)
        timer = QTimer(self, interval=250)
        timer.timeout.connect(self._tick)
        timer.start()

    def _build_layout(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("排程與開服倒數"))
        heading.addWidget(self.zone)
        heading.addStretch()
        heading.addWidget(self.load_button)
        layout.addLayout(heading)
        times = QGridLayout()
        for row, (name, value) in enumerate((("監測開始", self.monitor_time), ("表定開服", self.opening_time))):
            times.addWidget(QLabel(name), row, 0)
            times.addWidget(value, row, 1)
        times.addWidget(self.countdown, 0, 2, 2, 1)
        times.setColumnStretch(1, 1)
        layout.addLayout(times)
        actions = QHBoxLayout()
        actions.addWidget(self.status, 1)
        actions.addWidget(self.arm_button)
        actions.addWidget(self.cancel_button)
        layout.addLayout(actions)

    @property
    def armed(self) -> bool:
        return self._start.deadline is not None

    @property
    def opening_at(self) -> datetime | None:
        return self._schedule.opening_at if self._schedule is not None else None

    @Slot()
    def _choose_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "載入排程 YAML", str(self._path), "YAML (*.yaml *.yml)")
        if path:
            self.load_profile(Path(path))

    def load_profile(self, path: Path) -> None:
        if self.armed:
            return
        self._path = path
        self.load_button.setToolTip(str(path))
        try:
            self._schedule = load_schedule(path)
        except (OSError, UnicodeError, ValueError, YAMLError):
            self._schedule = None
            self.status.setText("無法載入排程，請檢查 YAML 的日期、時間與時區。")
        else:
            self.status.setText(_UNARMED)
        self._tick()

    def set_monitor_active(self, active: bool) -> None:
        self._active = active
        self._set_controls(datetime.now(UTC))

    def arm(self) -> None:
        if self._active or self._schedule is None:
            return
        now = datetime.now(UTC)
        if self._start.arm(self._schedule.monitor_at, now):
            self.status.setText("已啟用，等待監測時間")
            self.activity.emit("已啟用監測排程")
            self.armed_changed.emit()
        elif not self.armed:
            self.status.setText(_PAST)
        self._set_controls(now)

    @Slot()
    def cancel(self, message: str = "已取消監測排程") -> None:
        if self._start.cancel():
            self.status.setText(message)
            self.activity.emit(message)
            self.armed_changed.emit()
        self._set_controls(datetime.now(UTC))

    def show_start_result(self, message: str) -> None:
        self.status.setText(message)
        self.activity.emit(message)

    def _set_controls(self, now: datetime) -> None:
        self.load_button.setEnabled(not self.armed)
        self.cancel_button.setEnabled(self.armed)
        self.arm_button.setEnabled(self._schedule is not None and not self.armed and not self._active
                                   and now < self._schedule.monitor_at)

    @Slot()
    def _tick(self) -> None:
        now = datetime.now(UTC)
        if self._schedule is None:
            self.zone.clear()
            self.monitor_time.setText("—")
            self.opening_time.setText("—")
            self.countdown.setText("—")
        else:
            self.zone.setText(self._schedule.monitor_at.tzname())
            self.monitor_time.setText(self._schedule.monitor_at.strftime("%Y-%m-%d %H:%M:%S"))
            self.opening_time.setText(self._schedule.opening_at.strftime("%Y-%m-%d %H:%M:%S"))
            seconds = self._schedule.opening_seconds(now)
            days, seconds_in_day = divmod(seconds, 86400)
            hours, seconds_in_hour = divmod(seconds_in_day, 3600)
            minutes, seconds = divmod(seconds_in_hour, 60)
            if not (days or hours or minutes or seconds):
                self.countdown.setText("已到表定開服時間")
            else:
                clock = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
                self.countdown.setText(f"{days} 天 {clock}" if days else clock)
            if now >= self._schedule.monitor_at and self.status.text() == _UNARMED:
                self.status.setText(_PAST)
        if self._start.take_due(now):
            self.armed_changed.emit()
            self.start_due.emit()
        self._set_controls(now)
