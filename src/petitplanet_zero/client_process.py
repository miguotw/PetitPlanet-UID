"""Find, restart, and verify the selected Windows executable by process identity."""

import ctypes
from collections.abc import Callable
from ctypes import wintypes
from enum import StrEnum
from pathlib import Path
from subprocess import Popen

from .capture.win32 import ProcessIdentity, executable_key, identity_from_handle, process_identity
from .game_display import DisplaySettingsError, prepare_game_display


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD),
                ("heap", ctypes.c_size_t), ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
                ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD),
                ("name", wintypes.WCHAR * 260)]


_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_snapshot = _kernel32.CreateToolhelp32Snapshot
_snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
_snapshot.restype = wintypes.HANDLE
_first = _kernel32.Process32FirstW
_next = _kernel32.Process32NextW
for _function in (_first, _next):
    _function.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
    _function.restype = wintypes.BOOL
_open = _kernel32.OpenProcess
_open.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_open.restype = wintypes.HANDLE
_close = _kernel32.CloseHandle
_close.argtypes = (wintypes.HANDLE,)
_close.restype = wintypes.BOOL
_terminate = _kernel32.TerminateProcess
_terminate.argtypes = (wintypes.HANDLE, wintypes.UINT)
_terminate.restype = wintypes.BOOL

ProcessOwner = tuple[int, ProcessIdentity]


class ClientEvent(StrEnum):
    LAUNCHED = "已啟動遊戲客戶端"
    TERMINATED = "未知畫面持續 60 秒，已結束遊戲，等待重新啟動"
    DISPLAY_SETTINGS_FAILED = "無法套用遊戲視窗設定，暫緩啟動並稍後重試"


class ClientProcess:
    def __init__(self, executable: str):
        self.image = executable_key(executable)
        self.path = Path(executable)
        self.child: Popen | None = None

    def owners(self) -> tuple[ProcessOwner, ...] | None:
        snapshot = _snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if snapshot == ctypes.c_void_p(-1).value or not snapshot:
            raise ctypes.WinError(ctypes.get_last_error())
        entry = _ProcessEntry(size=ctypes.sizeof(_ProcessEntry))
        owners = []
        try:
            more = _first(snapshot, ctypes.byref(entry))
            while more:
                if entry.name.casefold() == self.path.name.casefold():
                    identity = process_identity(entry.pid)
                    if identity is None:
                        return None
                    if identity.image == self.image:
                        owners.append((entry.pid, identity))
                more = _next(snapshot, ctypes.byref(entry))
            if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            _close(snapshot)
        return tuple(owners)

    def launch(self, cancelled: Callable[[], bool]) -> bool:
        if self.owners() != () or cancelled():
            return False
        arguments = [str(self.path)]
        if self.path.name.casefold() == "petitplanet.exe":
            arguments.extend(prepare_game_display())
            if self.owners() != () or cancelled():
                return False
        self.child = Popen(arguments, cwd=self.path.parent)
        return True

    def terminate(self, owner: ProcessOwner, cancelled: Callable[[], bool]) -> bool:
        pid, identity = owner
        if identity.image != self.image or self.owners() != (owner,) or cancelled():
            return False
        handle = _open(0x1001, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE
        if not handle:
            return False
        try:
            if identity_from_handle(handle) != identity or cancelled():
                return False
            if not _terminate(handle, 1):
                raise ctypes.WinError(ctypes.get_last_error())
            return True
        finally:
            _close(handle)


class ClientWatchdog:
    """Apply the restart policy using monotonic time and an injectable process port."""

    def __init__(self, client: ClientProcess, cancelled: Callable[[], bool]):
        self.client = client
        self.cancelled = cancelled
        self._scan_at = 0.0
        self._launch_at = 0.0
        self._missing_since: float | None = None
        self._unknown: tuple[ProcessOwner, float] | None = None

    def reset(self) -> None:
        self._missing_since = None
        self._unknown = None

    def tick(self, now: float, unknown_owner: ProcessOwner | None, *, missing_grace: float = 3.0) -> ClientEvent | None:
        if self.cancelled():
            self.reset()
            return None
        if unknown_owner is None:
            self._unknown = None
        elif self._unknown is None or self._unknown[0] != unknown_owner:
            self._unknown = (unknown_owner, now)
        if now < self._scan_at:
            return None
        self._scan_at = now + 1.0
        owners = self.client.owners()
        if owners == ():
            if self._missing_since is None:
                self._missing_since = now
            if now - self._missing_since >= missing_grace and now >= self._launch_at:
                try:
                    launched = self.client.launch(self.cancelled)
                except DisplaySettingsError:
                    self._launch_at = now + 8.0
                    return ClientEvent.DISPLAY_SETTINGS_FAILED
                if launched:
                    self.reset()
                    self._launch_at = now + 8.0
                    return ClientEvent.LAUNCHED
            return None
        self._missing_since = None
        if self._unknown is not None:
            owner, since = self._unknown
            if owners == (owner,) and now - since >= 60.0 and self.client.terminate(owner, self.cancelled):
                self._unknown = None
                return ClientEvent.TERMINATED
        return None
