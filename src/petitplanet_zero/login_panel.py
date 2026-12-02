"""Display login status and exercise recovery with an in-process mock client."""

from datetime import datetime
from pathlib import Path
from threading import Event
from time import monotonic

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
from yaml import YAMLError

from .auth.config import load_login
from .auth.mock import MockClient, create_simulation
from .auth.policy import load_policy
from .auth.recovery import LoginRecovery, RecoveryPolicy
from .fsm import State, Transition


_ENV_STATUS = {
    "enabled": "已啟用，帳密欄位齊全",
    "disabled": "已關閉",
    "missing": "未找到 .env，已停用",
    "unreadable": "無法讀取 .env，已停用",
    "invalid_switch": "開關值無效，已停用",
    "incomplete": "帳密欄位不完整，已停用",
}

_MONITOR_STATUS = {
    State.IDLE: "待命",
    State.SEARCHING: "等待辨識",
    State.PAUSED: "已暫停",
    State.STOPPED: "已停止",
    State.ERROR: "監測異常",
    State.UNKNOWN: "畫面尚未確認",
    State.AUTH_REQUIRED: "偵測到登入提示，請手動登入",
    State.SESSION_EXPIRED: "工作階段已失效，請手動登入",
    State.CAPTCHA_REQUIRED: "需要人工處理驗證碼",
    State.MFA_REQUIRED: "需要人工完成多因素驗證",
    State.RATE_LIMIT: "偵測到限流，請等候",
    State.MANUAL_REQUIRED: "偵測到安全提示，需要人工接管",
}

_SIM_STATUS = {
    State.IDLE: "準備模擬",
    State.AUTH_REQUIRED: "需要登入",
    State.SESSION_EXPIRED: "工作階段已失效",
    State.LOGIN_FORM: "已確認模擬表單",
    State.CREDENTIAL_INPUT: "輸入虛構憑證",
    State.AUTHENTICATING: "已提交，等候結果",
    State.AUTH_SUCCESS: "模擬登入成功",
    State.AUTH_FAILED: "本次登入失敗",
    State.AUTH_COOLDOWN: "冷卻後重試",
    State.CAPTCHA_REQUIRED: "需要人工接管驗證碼",
    State.MFA_REQUIRED: "需要人工接管多因素驗證",
    State.RATE_LIMIT: "觸發限流，等待人工接管",
    State.MANUAL_REQUIRED: "需要人工接管",
    State.STOPPED: "模擬已停止",
    State.ERROR: "模擬發生錯誤，已停止",
}

_HANDOFF = frozenset({State.CAPTCHA_REQUIRED, State.MFA_REQUIRED, State.RATE_LIMIT, State.MANUAL_REQUIRED})


class LoginPanel(QFrame):
    activity = Signal(str)
    notification = Signal(object)

    def __init__(self, dotenv_path: Path, policy_path: Path | None = None, parent=None, *, emergency: Event | None = None):
        super().__init__(parent, objectName="metrics")
        self._dotenv_path = dotenv_path
        self._policy_path = policy_path
        self._emergency = emergency
        self._policy: RecoveryPolicy | None = None
        self._simulation: tuple[MockClient, LoginRecovery] | None = None
        self._failures = 0
        self._timer = QTimer(self, interval=60)
        self._timer.timeout.connect(self._tick)

        self.env_status = QLabel()
        self.env_status.setWordWrap(True)
        self.monitor_status = QLabel(_MONITOR_STATUS[State.IDLE])
        self.monitor_status.setWordWrap(True)
        self.sim_status = QLabel("尚未執行")
        self.sim_status.setWordWrap(True)
        self.last_success = QLabel("—")
        self.failures = QLabel("—")
        self.retry_limit = QLabel()
        self.cooldown = QLabel()
        self.scenario = QComboBox()
        self.scenario.addItem("啟動時需要登入", "startup")
        self.scenario.addItem("工作階段失效", "expired")
        self.scenario.addItem("登入失敗後重試", "retry")
        self.scenario.addItem("多因素驗證接管", "mfa")
        self.start_button = QPushButton("模擬登入")
        self.start_button.clicked.connect(self.start_simulation)
        self.stop_button = QPushButton("停止模擬")
        self.stop_button.clicked.connect(self.stop_simulation)
        self.reload_button = QPushButton("重新讀取設定")
        self.reload_button.clicked.connect(self.reload_settings)
        self._build_layout()
        self.reload_settings()

    def _build_layout(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        heading = QHBoxLayout()
        heading.addWidget(QLabel("登入狀態"))
        heading.addStretch()
        heading.addWidget(self.reload_button)
        layout.addLayout(heading)
        values = QGridLayout()
        for index, (caption, value) in enumerate((
            (".env 自動登入", self.env_status), ("實際監測", self.monitor_status),
            ("模擬狀態", self.sim_status), ("最近模擬成功", self.last_success),
            ("本次模擬失敗", self.failures), ("重試上限", self.retry_limit), ("重試冷卻", self.cooldown),
        )):
            row, pair = divmod(index, 2)
            values.addWidget(QLabel(caption), row, pair * 2)
            values.addWidget(value, row, pair * 2 + 1)
        values.setColumnStretch(1, 1)
        values.setColumnStretch(3, 1)
        layout.addLayout(values)
        actions = QHBoxLayout()
        actions.addWidget(self.scenario, 1)
        actions.addWidget(self.start_button)
        actions.addWidget(self.stop_button)
        layout.addLayout(actions)

    def set_monitor_state(self, state: State) -> None:
        attention = state in _HANDOFF or state in (State.AUTH_REQUIRED, State.SESSION_EXPIRED)
        self._show_status(self.monitor_status, _MONITOR_STATUS.get(state, "未偵測到登入提示"), attention)

    @staticmethod
    def _show_status(label: QLabel, message: str, attention: bool = False) -> None:
        label.setText(message)
        tone = "attention" if attention else ""
        if label.property("tone") != tone:
            label.setProperty("tone", tone)
            label.style().unpolish(label)
            label.style().polish(label)

    @Slot()
    def reload_settings(self) -> None:
        self.env_status.setText(_ENV_STATUS[load_login(self._dotenv_path).status])
        try:
            self._policy = load_policy(self._policy_path) if self._policy_path is not None else RecoveryPolicy()
        except (OSError, UnicodeError, ValueError, YAMLError):
            self._policy = None
            self.retry_limit.setText("設定無效")
        else:
            attempts = self._policy.max_attempts
            self.retry_limit.setText(f"{attempts - 1} 次（最多提交 {attempts} 次）")
        self._show_cooldown(None)
        self._set_controls()

    def _show_cooldown(self, remaining: float | None) -> None:
        duration = f"{self._policy.cooldown:g} 秒" if self._policy is not None else "—"
        self.cooldown.setText(duration if remaining is None else f"{duration} · 剩 {remaining:.1f} 秒")

    def _set_controls(self) -> None:
        running = self._simulation is not None
        self.start_button.setEnabled(not running and self._policy is not None)
        self.stop_button.setEnabled(running)
        self.scenario.setEnabled(not running)
        self.reload_button.setEnabled(not running)

    @Slot()
    def start_simulation(self) -> None:
        if self._simulation is not None or self._policy is None:
            return
        if self._emergency is not None and self._emergency.is_set():
            return
        self._simulation = create_simulation(self.scenario.currentData(), Event(), self._policy,
                                             emergency=self._emergency)
        self._failures = 0
        self.failures.setText("0 次")
        self._show_status(self.sim_status, _SIM_STATUS[State.IDLE])
        self._set_controls()
        self._timer.start()

    @Slot()
    def stop_simulation(self) -> None:
        if self._simulation is not None:
            _, recovery = self._simulation
            self._report(recovery.stop())
            self._finish()

    @Slot()
    def _tick(self) -> None:
        if self._simulation is None:
            return
        client, recovery = self._simulation
        try:
            now = monotonic()
            transition = recovery.tick(client.frame(), now)
        except Exception:
            previous = recovery.state
            recovery.stop()
            self._show_status(self.sim_status, _SIM_STATUS[State.ERROR], True)
            self.activity.emit(_SIM_STATUS[State.ERROR])
            self.notification.emit(Transition(previous, State.ERROR, "simulation_error", True))
            self._finish()
            return
        self._report(transition)
        self._show_cooldown(recovery.cooldown_remaining(now))
        if recovery.state in _HANDOFF or recovery.state in (State.AUTH_SUCCESS, State.STOPPED):
            recovery.stop()
            self._finish()

    def _report(self, transition: Transition | None) -> None:
        if transition is None:
            return
        state = transition.state
        message = _SIM_STATUS[state]
        if transition.reason == "attempt_limit":
            message = "已達重試上限，需要人工接管"
        if state == State.AUTH_FAILED or transition.reason == "bad_password":
            self._failures += 1
            self.failures.setText(f"{self._failures} 次")
        if state == State.AUTH_SUCCESS:
            self.last_success.setText(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        self._show_status(self.sim_status, message, state in _HANDOFF)
        self.activity.emit(message)
        if transition.notify:
            self.notification.emit(transition)

    def _finish(self) -> None:
        self._timer.stop()
        self._simulation = None
        self._show_cooldown(None)
        self._set_controls()
