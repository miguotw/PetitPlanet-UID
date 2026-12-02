"""Deliver fixed, credential-free messages through the Windows desktop."""

import winsound

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QStyle, QSystemTrayIcon

from .fsm import State, Transition


_MESSAGES = {
    State.READY: ("偵測到疑似開服", "請查看遊戲視窗，確認是否可以進入。"),
    State.QUEUE: ("正在排隊", "遊戲客戶端目前顯示排隊狀態。"),
    State.AUTH_SUCCESS: ("登入成功", "已確認登入結果。"),
    State.ERROR: ("監測異常", "請查看監測器的事件日誌。"),
    State.PAUSED: ("目標視窗無法擷取", "請確認目標視窗仍在桌面上。"),
    State.TIMEOUT: ("連線逾時", "請查看遊戲客戶端的連線狀態。"),
    State.RATE_LIMIT: ("偵測到限流", "請等候並查看遊戲客戶端提示。"),
    State.AUTH_REQUIRED: ("需要手動登入", "請在遊戲客戶端完成登入。"),
    State.SESSION_EXPIRED: ("登入工作階段已失效", "請在遊戲客戶端重新登入。"),
    State.CAPTCHA_REQUIRED: ("需要人工處理驗證碼", "請查看遊戲客戶端。"),
    State.MFA_REQUIRED: ("需要人工完成多因素驗證", "請查看遊戲客戶端。"),
    State.MANUAL_REQUIRED: ("需要人工接管", "請查看登入狀態與事件日誌。"),
}

_WARNINGS = frozenset({State.ERROR, State.PAUSED, State.TIMEOUT, State.RATE_LIMIT,
                       State.CAPTCHA_REQUIRED, State.MFA_REQUIRED, State.MANUAL_REQUIRED})


class DesktopNotifications(QObject):
    unavailable = Signal(str)

    def __init__(self, window):
        super().__init__(window)
        self.banner_enabled = True
        self.sound_enabled = True
        icon = window.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip("PetitPlanet-Zero")
        self.tray.messageClicked.connect(window.showNormal)
        self.tray.show()

    def transition(self, event: Transition, *, simulated: bool = False) -> None:
        # Capture availability is an episode, independent of the FSM's PAUSED state.
        if event.notify and event.state != State.PAUSED:
            self.publish(event.state, simulated=simulated)

    def publish(self, state: State, *, simulated: bool = False) -> None:
        if state in _MESSAGES:
            title, message = _MESSAGES[state]
            if simulated:
                title = f"模擬 · {title}"
                message = "來自本機模擬登入。請查看登入狀態面板。"
            self._deliver(title, message, warning=state in _WARNINGS)

    def test(self) -> None:
        self._deliver("測試通知", "PetitPlanet-Zero 的桌面通知測試。")

    def _deliver(self, title: str, message: str, *, warning: bool = False) -> None:
        if self.banner_enabled:
            if self.tray.isSystemTrayAvailable() and self.tray.supportsMessages():
                icon = QSystemTrayIcon.MessageIcon.Warning if warning else QSystemTrayIcon.MessageIcon.Information
                self.tray.showMessage(title, message, icon)
            else:
                self.unavailable.emit("Windows 通知區目前無法顯示通知")
        if self.sound_enabled:
            alias = "SystemExclamation" if warning else "SystemAsterisk"
            try:
                winsound.PlaySound(alias, winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_SYSTEM)
            except RuntimeError:
                self.unavailable.emit("Windows 提示音播放失敗")

    def close(self) -> None:
        self.tray.hide()
