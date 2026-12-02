"""Open the PetitPlanet-Zero desktop monitor."""

import argparse
import sys
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from time import monotonic

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QPlainTextEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)
from yaml import YAMLError

from .capture.win32 import executable_key, foreground_window
from .desktop_notifications import DesktopNotifications
from .entry_policy import load_entry_policy
from .fsm import State, Transition
from .gui_monitor import MonitorThread, MonitorUpdate
from .input.hotkey import GlobalStopHotkey
from .login_panel import LoginPanel
from .preview_canvas import PreviewCanvas
from .privileges import ELEVATION_ARG, elevate_desktop
from .roi_editor import RoiEditor
from .rules import load_rules
from .schedule_panel import SchedulePanel
from .vision import load_settings


_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _config_path(path: Path | str) -> Path:
    return (_PROJECT_ROOT / path).resolve()


_STYLE = """
QMainWindow, QDialog, QWidget#content { background: #151921; color: #ecf0f5; }
QScrollArea#dashboard { border: none; background: #151921; }
QWidget { color: #ecf0f5; }
QLabel#heading { font-size: 24px; font-weight: 700; }
QLabel[tone="muted"] { color: #aab7c8; }
QLabel[tone="attention"] { color: #ffd184; font-weight: 600; }
QLabel#state { color: #a8e6dc; font-weight: 700; }
QLabel#scheduleCountdown { color: #a8e6dc; font-size: 20px; font-weight: 700; }
QFrame#metrics { background: #1d2530; border: 1px solid #343f50; border-radius: 8px; }
QLineEdit, QPlainTextEdit, QComboBox, QDoubleSpinBox { background: #10141c; border: 1px solid #3a4658;
                           border-radius: 5px; padding: 6px; }
QLineEdit:focus, QPushButton:focus { border: 1px solid #80d5c7; }
QPushButton { background: #283445; border: 1px solid #45536a; border-radius: 5px;
              min-height: 27px; padding: 2px 14px; }
QPushButton#start:enabled { background: #9fe0d2; color: #102923; font-weight: 700; }
QPushButton#emergency { border-color: #996569; color: #ffc1c3; }
QPushButton:disabled, QLineEdit:disabled { color: #818c9d; background: #202731; }
"""

_ISSUES = {
    "target_missing": "找不到指定視窗",
    "target_ambiguous": "符合條件的視窗不只一個",
    "target_identity_unavailable": "無法確認同名視窗的 EXE 路徑",
    "target_unavailable": "目標視窗目前無法擷取",
    "target_changed_during_capture": "視窗正在移動或調整大小",
    "client_area_off_screen": "目標畫面超出顯示範圍",
    "capture_failed": "擷取失敗",
    "invalid_frame": "本次未取得有效畫面",
}


class MonitorWindow(QMainWindow):
    emergency_requested = Signal()

    def __init__(self, title: str, roi: Path, states: Path, *,
                 login_policy: Path | None = None, dotenv_path: Path | None = None,
                 schedule_path: Path | None = None, executable: str = ""):
        super().__init__()
        self.setWindowTitle("PetitPlanet-Zero")
        self.resize(760, min(900, self.screen().availableGeometry().height() - 48))
        self.setMinimumWidth(560)
        self.setStyleSheet(_STYLE)
        self._worker: MonitorThread | None = None
        self._started_at: float | None = None
        self._paused = False
        self._pending_pause = False
        self._stopping = False
        self._closing = False
        self._emergency = Event()
        self._emergency_stopping = False
        self._failed = False
        self._scheduled_run = False
        self._entry_completed = False
        self._issue: str | None = None
        self._last_reference = None
        self._roi_editor: RoiEditor | None = None

        self.title_input = QLineEdit(title)
        self.title_input.setPlaceholderText("輸入完整視窗標題")
        self.exe_input = QLineEdit(executable)
        self.exe_input.setPlaceholderText("選擇 EXE 以自動重連")
        self.roi_input = QLineEdit(str(_config_path(roi)), readOnly=True)
        self.rules_input = QLineEdit(str(_config_path(states)), readOnly=True)
        self.start_button = QPushButton("開始監測", objectName="start")
        self.pause_button = QPushButton("暫停")
        self.stop_button = QPushButton("停止")
        self.emergency_button = QPushButton("緊急停止", objectName="emergency")
        self.emergency_button.clicked.connect(self._emergency_stop)
        self.emergency_requested.connect(self._emergency_stop, Qt.ConnectionType.QueuedConnection)
        self.roi_button = QPushButton("ROI 編輯")
        self.roi_button.clicked.connect(self._open_roi_editor)
        self.start_button.clicked.connect(self._start)
        self.pause_button.clicked.connect(self._toggle_pause)
        self.stop_button.clicked.connect(self._stop)

        self.state = QLabel(State.IDLE, objectName="state")
        self.detail = self._muted("等待開始")
        self.reading = QLabel("—")
        self.reading.setTextFormat(Qt.TextFormat.PlainText)
        self.reading.setWordWrap(True)
        self.fps = QLabel("—")
        self.capture_time = QLabel("—")
        self.recognition_time = QLabel("—")
        self.elapsed = QLabel("00:00:00")
        self.clock = QLabel()
        self.events = QPlainTextEdit(readOnly=True, maximumBlockCount=500)
        self.events.setMinimumHeight(110)
        self.notifications = DesktopNotifications(self)
        self.notifications.unavailable.connect(self._log)
        self.banner_switch = QCheckBox("Windows 桌面通知", checked=True)
        self.sound_switch = QCheckBox("本機提示音", checked=True)
        self.notification_test = QPushButton("測試通知")
        self.banner_switch.toggled.connect(self._update_notification_settings)
        self.sound_switch.toggled.connect(self._update_notification_settings)
        self.notification_test.clicked.connect(self.notifications.test)
        self._entry_policy = None
        self._entry_policy_error = ""
        try:
            self._entry_policy = load_entry_policy(_PROJECT_ROOT / "config/auto-entry.yaml")
        except ValueError as error:
            self._entry_policy_error = f"config/auto-entry.yaml 設定錯誤。{error}"
        except (OSError, YAMLError):
            self._entry_policy_error = "無法載入 config/auto-entry.yaml，請檢查檔案及 YAML 格式。"
        if self._entry_policy_error:
            self._log(self._entry_policy_error)
        self.login_panel = LoginPanel(dotenv_path or _PROJECT_ROOT / ".env", login_policy, self, emergency=self._emergency)
        self.login_panel.activity.connect(self._log_login)
        self.login_panel.notification.connect(self._notify_login)
        self.schedule_panel = SchedulePanel(schedule_path or _PROJECT_ROOT / "config/schedule.example.yaml", self)
        self.schedule_panel.arm_requested.connect(self._arm_schedule)
        self.schedule_panel.start_due.connect(self._start_scheduled)
        self.schedule_panel.armed_changed.connect(self._set_controls)
        self.schedule_panel.activity.connect(self._log)
        self.preview_switch = QCheckBox("顯示公開狀態即時預覽")
        self.preview = PreviewCanvas("等待目標視窗取得焦點，並確認公開狀態。")
        self.preview_switch.toggled.connect(self.preview.setVisible)
        self.preview.hide()
        self._build_layout()
        self._set_controls()
        self._hotkey = GlobalStopHotkey(self._emergency, self.emergency_requested.emit)
        self._hotkey.__enter__()
        if self._hotkey.registered:
            self.emergency_button.setText("緊急停止 · Ctrl+Alt+F11")
        else:
            message = f"無法註冊 Ctrl+Alt+F11（Win32 {self._hotkey.error_code}），可使用緊急停止按鈕。"
            self.emergency_button.setToolTip(message)
            self._log(message)
        timer = QTimer(self, interval=250)
        timer.timeout.connect(self._tick_clock)
        timer.start()
        self._tick_clock()
        privacy_timer = QTimer(self, interval=100)
        privacy_timer.timeout.connect(self._check_preview)
        privacy_timer.start()

    @staticmethod
    def _muted(text: str) -> QLabel:
        label = QLabel(text)
        label.setProperty("tone", "muted")
        return label

    def _file_picker(self, field: QLineEdit, caption: str, file_filter: str) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        browse = QPushButton("瀏覽")

        def choose():
            selected, _ = QFileDialog.getOpenFileName(self, caption, field.text(), file_filter)
            if selected:
                field.setText(str(_config_path(selected)) if field.isReadOnly() else selected)

        browse.clicked.connect(choose)
        layout.addWidget(field)
        layout.addWidget(browse)
        return row

    def _build_layout(self) -> None:
        content = QWidget(objectName="content")
        scroll = QScrollArea(widgetResizable=True, objectName="dashboard")
        scroll.setWidget(content)
        self.setCentralWidget(scroll)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(12)
        header = QHBoxLayout()
        header.addWidget(QLabel("PetitPlanet-Zero", objectName="heading"))
        header.addStretch()
        header.addWidget(self.clock)
        header.addWidget(self.emergency_button)
        layout.addLayout(header)
        self.target_fields = QWidget()
        form = QFormLayout(self.target_fields)
        form.setContentsMargins(0, 0, 0, 0)
        form.addRow("視窗標題", self.title_input)
        form.addRow("EXE 路徑", self._file_picker(self.exe_input, "選擇目標程式", "EXE (*.exe)"))
        form.addRow("ROI 設定", self._file_picker(self.roi_input, "選擇 YAML 設定", "YAML (*.yml *.yaml)"))
        form.addRow("狀態規則", self._file_picker(self.rules_input, "選擇 YAML 設定", "YAML (*.yml *.yaml)"))
        layout.addWidget(self.target_fields)

        controls = QHBoxLayout()
        for button in (self.start_button, self.pause_button, self.stop_button, self.roi_button):
            controls.addWidget(button)
        controls.addStretch()
        controls.addWidget(self.state)
        controls.addWidget(self.detail)
        layout.addLayout(controls)

        panel = QFrame(objectName="metrics")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(14, 10, 14, 10)
        metric_row = QHBoxLayout()
        for caption, value in (("擷取 FPS", self.fps), ("擷取耗時", self.capture_time),
                               ("辨識耗時", self.recognition_time), ("運行時間", self.elapsed)):
            column = QVBoxLayout()
            column.addWidget(self._muted(caption))
            column.addWidget(value)
            metric_row.addLayout(column, 1)
        panel_layout.addLayout(metric_row)
        panel_layout.addWidget(self._muted("最近的公開狀態 OCR"))
        panel_layout.addWidget(self.reading)
        layout.addWidget(panel)
        layout.addWidget(self.schedule_panel)
        layout.addWidget(self.login_panel)
        layout.addWidget(self.preview_switch)
        layout.addWidget(self.preview, 1)
        activity = QHBoxLayout()
        activity.addWidget(QLabel("事件日誌"))
        activity.addStretch()
        activity.addWidget(self.banner_switch)
        activity.addWidget(self.sound_switch)
        activity.addWidget(self.notification_test)
        layout.addLayout(activity)
        layout.addWidget(self.events, 1)

    def _set_controls(self) -> None:
        active = self._worker is not None
        armed = self.schedule_panel.armed
        self.target_fields.setEnabled(not active and not armed)
        self.preview_switch.setEnabled(not active and not armed)
        self.roi_button.setEnabled(not armed)
        self.start_button.setEnabled(not active)
        self.pause_button.setEnabled(active and not self._stopping and not self._pending_pause)
        self.pause_button.setText("繼續" if self._paused else "暫停")
        self.stop_button.setEnabled(active and not self._stopping)
        self.schedule_panel.set_monitor_active(active)

    def _tick_clock(self) -> None:
        self.clock.setText(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        if self._started_at is not None:
            self.elapsed.setText(str(timedelta(seconds=int(monotonic() - self._started_at))).zfill(8))

    def _log(self, message: str) -> None:
        now = datetime.now().isoformat(sep=" ", timespec="milliseconds")
        self.events.appendPlainText(f"{now}  {message}")
        scrollbar = self.events.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    @Slot(str)
    def _log_login(self, message: str) -> None:
        self._log(f"登入模擬 · {message}")

    @Slot(object)
    def _notify_login(self, transition: Transition) -> None:
        if not self._emergency.is_set():
            self.notifications.transition(transition, simulated=True)

    @Slot()
    def _update_notification_settings(self) -> None:
        self.notifications.banner_enabled = self.banner_switch.isChecked()
        self.notifications.sound_enabled = self.sound_switch.isChecked()
        self.notification_test.setEnabled(self.notifications.banner_enabled or self.notifications.sound_enabled)

    @Slot()
    def _open_roi_editor(self) -> None:
        roi = self.roi_input.text().strip()
        rules = self.rules_input.text().strip()
        editor = RoiEditor(Path(roi) if roi else None, Path(rules) if rules else None, self._last_reference, self)
        self._roi_editor = editor
        editor.saved.connect(self._set_saved_roi)
        editor.finished.connect(self._editor_finished)
        editor.open()

    @Slot(str)
    def _set_saved_roi(self, path: str) -> None:
        self.roi_input.setText(str(_config_path(path)))

    @Slot()
    def _editor_finished(self) -> None:
        self._roi_editor.deleteLater()
        self._roi_editor = None

    @Slot()
    def _check_preview(self) -> None:
        shown = self.preview.source
        if shown is not None and (foreground_window() != shown.hwnd or monotonic() - shown.sampled_at > 0.75):
            self.preview.set_source(None)

    def _monitor_arguments(self, error_display: QLabel) -> tuple[str, str, Path, Path, datetime] | None:
        title = self.title_input.text()
        executable = self.exe_input.text().strip()
        roi = self.roi_input.text().strip()
        states = self.rules_input.text().strip()
        if not title.strip() or not executable:
            error_display.setText("請輸入完整視窗標題並選擇遊戲 EXE 路徑")
            return None
        try:
            executable_key(executable)
        except ValueError:
            error_display.setText("請選擇完整的 EXE 路徑")
            return None
        if not Path(executable).is_file():
            error_display.setText("找不到指定的遊戲 EXE，請重新選擇")
            return None
        if not roi or not states:
            error_display.setText("請選擇 ROI 設定與狀態規則")
            return None
        if self._entry_policy is None:
            error_display.setText(self._entry_policy_error)
            return None
        opening_at = self.schedule_panel.opening_at
        if opening_at is None:
            error_display.setText("請載入包含有效開服時間的排程設定")
            return None
        return title, executable, Path(roi), Path(states), opening_at

    @Slot()
    def _arm_schedule(self) -> None:
        if self._worker is not None or self._closing or self._emergency.is_set():
            return
        arguments = self._monitor_arguments(self.schedule_panel.status)
        if arguments is None:
            return
        _, _, roi, states, _ = arguments
        try:
            load_rules(states, load_settings(roi))
        except (OSError, UnicodeError, ValueError, YAMLError):
            self.schedule_panel.status.setText("啟用前請檢查 ROI 設定與狀態規則 YAML。")
            return
        if not self._emergency.is_set():
            self.schedule_panel.arm()

    @Slot()
    def _start(self) -> None:
        self._start_monitoring(scheduled=False)

    @Slot()
    def _start_scheduled(self) -> None:
        if self._emergency.is_set():
            self.schedule_panel.show_start_result("緊急停止，已取消待執行排程")
            return
        if self._start_monitoring(scheduled=True):
            self.schedule_panel.show_start_result("監測排程已觸發")
        else:
            self.schedule_panel.show_start_result("排程未能啟動，請檢查設定後手動開始。")

    def _start_monitoring(self, *, scheduled: bool) -> bool:
        if self._worker is not None or self._closing or self._emergency.is_set():
            return False
        arguments = self._monitor_arguments(self.detail)
        if arguments is None:
            return False
        if not scheduled:
            self.schedule_panel.cancel("已手動開始，取消待執行排程")
        title, executable, roi, states, opening_at = arguments
        assert self._entry_policy is not None
        worker = MonitorThread(title, roi, states, self, executable=executable,
                               preview=self.preview_switch.isChecked(), emergency=self._emergency,
                               opening_at=opening_at, entry_policy=self._entry_policy)
        self._worker = worker
        self._entry_completed = False
        self._scheduled_run = scheduled
        self._started_at = monotonic()
        self._failed = self._paused = self._pending_pause = self._stopping = self._emergency_stopping = False
        self._issue = None
        self._clear_metrics()
        self._tick_clock()
        self.state.setText(State.SEARCHING)
        self.login_panel.set_monitor_state(State.SEARCHING)
        self.detail.setText("正在載入監測設定")
        worker.update.connect(self._render_sample)
        worker.transition.connect(self._record_transition)
        worker.pause_changed.connect(self._on_pause)
        worker.failed.connect(self._on_failure)
        worker.activity.connect(self._log)
        worker.completed.connect(self._on_entry_completed)
        worker.finished.connect(self._on_finished)
        self._set_controls()
        worker.start()
        return True

    def _clear_metrics(self) -> None:
        for label in (self.fps, self.capture_time, self.recognition_time, self.reading):
            label.setText("—")
        self._last_reference = None
        self.preview.set_source(None)

    @Slot()
    def _toggle_pause(self) -> None:
        if self._worker is not None:
            self._pending_pause = True
            self.detail.setText("正在繼續" if self._paused else "正在暫停")
            self._clear_metrics()
            self._worker.request_pause(not self._paused)
            self._set_controls()

    @Slot()
    def _stop(self) -> None:
        self.schedule_panel.cancel()
        if self._worker is not None and not self._stopping:
            self._stopping = True
            self.detail.setText("正在停止")
            self._clear_metrics()
            self._worker.request_stop()
            self._set_controls()

    @Slot()
    def _emergency_stop(self) -> None:
        if self._closing:
            return
        self._emergency.set()
        self._emergency_stopping = True
        self._log("已觸發緊急停止")
        self.schedule_panel.cancel("緊急停止，已取消待執行排程")
        self.login_panel.stop_simulation()
        self._stop()
        self._clear_metrics()
        self.detail.setText("已緊急停止")
        if self._worker is None:
            self.state.setText(State.STOPPED)
            self.login_panel.set_monitor_state(State.STOPPED)
        self._emergency.clear()

    @Slot(bool)
    def _on_pause(self, paused: bool) -> None:
        if self._stopping:
            return
        self._paused = paused
        self._pending_pause = False
        self.detail.setText("已暫停" if paused else "正在重新擷取")
        self._log("暫停擷取" if paused else "恢復擷取")
        self._set_controls()

    @Slot(object)
    def _render_sample(self, sample: MonitorUpdate) -> None:
        if self._paused or self._pending_pause or self._stopping or self._emergency.is_set():
            return
        self.state.setText(sample.state)
        if sample.preview is not None:
            self._last_reference = sample.preview
        elif sample.issue or sample.reading is None:
            self._last_reference = None
        self.preview.set_source(sample.preview)
        self._check_preview()
        issue = _ISSUES.get(sample.issue, "目標目前無法擷取") if sample.issue else None
        self.detail.setText(issue or (f"進度條約 {sample.progress:.0%}" if sample.progress is not None else "監測中"))
        if self._issue != issue:
            self._log(issue or "已恢復擷取")
            if issue is not None and self._issue is None:
                self.notifications.publish(State.PAUSED)
        self._issue = issue
        self.fps.setText(f"{sample.fps:.1f}" if sample.fps is not None else "—")
        self.capture_time.setText(f"{sample.capture_ms:.1f} ms" if sample.capture_ms is not None else "—")
        self.recognition_time.setText(f"{sample.recognition_ms:.1f} ms" if sample.recognition_ms is not None else "—")
        if sample.reading is None:
            self.reading.setText("—")
        else:
            phrase, confidence = sample.reading
            self.reading.setText(f"{phrase}  ·  {confidence:.1%}")

    @Slot(object)
    def _record_transition(self, event: Transition) -> None:
        self.state.setText(event.state)
        self.login_panel.set_monitor_state(event.state)
        self._log(f"{event.previous} → {event.state}")
        if event.notify:
            self._log(f"通知事件 · {event.state}")
            if not self._stopping and not self._emergency.is_set():
                self.notifications.transition(event)

    @Slot(str)
    def _on_failure(self, message: str) -> None:
        reported = self.state.text() == State.ERROR
        self._failed = True
        self._clear_metrics()
        self.state.setText(State.ERROR)
        self.login_panel.set_monitor_state(State.ERROR)
        self.detail.setText(message)
        self._log(message)
        if not reported and not self._stopping and not self._emergency.is_set():
            self.notifications.publish(State.ERROR)
        if self._scheduled_run:
            self.schedule_panel.show_start_result("排程觸發後監測已中止，請查看事件日誌。")

    @Slot()
    def _on_entry_completed(self) -> None:
        self._entry_completed = True

    @Slot()
    def _on_finished(self) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        self._tick_clock()
        self._started_at = None
        self._paused = self._pending_pause = self._stopping = False
        self._clear_metrics()
        if self._entry_completed and not self._emergency_stopping:
            self.state.setText(State.IN_GAME)
            self.login_panel.set_monitor_state(State.IN_GAME)
            self.detail.setText("已確認進入遊戲")
        elif not self._failed or self._emergency_stopping:
            self.state.setText(State.STOPPED)
            self.login_panel.set_monitor_state(State.STOPPED)
            self.detail.setText("已緊急停止" if self._emergency_stopping else "已停止")
        self._set_controls()
        if self._closing:
            self.close()

    def closeEvent(self, event) -> None:
        self._closing = True
        self.login_panel.stop_simulation()
        self._stop()
        if self._worker is not None:
            event.ignore()
        else:
            self._hotkey.__exit__(None, None, None)
            self.notifications.close()
            super().closeEvent(event)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title", default="", help="exact Win32 window title")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--pid", default="", help=argparse.SUPPRESS)
    target.add_argument("--exe", default="", help="full executable path for automatic window reconnection")
    parser.add_argument("--config", type=Path, default=Path("config/roi.example.yaml"))
    parser.add_argument("--states", type=Path, default=Path("config/states.example.yaml"))
    parser.add_argument("--login-policy", type=Path, help="YAML file for login retry and cooldown settings")
    parser.add_argument("--schedule", type=Path, help="YAML file with planned monitor and opening times")
    parser.add_argument("--auto-entry", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(ELEVATION_ARG, action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.pid:
        parser.error("桌面版請使用 --exe。僅以 PID 監測時請使用 petitplanet_zero.main。")
    exit_code = elevate_desktop(sys.argv[1:], relaunched=options.elevation_relaunch)
    if exit_code is not None:
        return exit_code
    app = QApplication([])
    app.setStyle("Fusion")
    window = MonitorWindow(options.title, options.config, options.states,
                           login_policy=options.login_policy, schedule_path=options.schedule,
                           executable=options.exe)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
