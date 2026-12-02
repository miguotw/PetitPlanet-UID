"""Windows global emergency stop, using a thread-level hotkey registration."""

import ctypes
import logging
from collections.abc import Callable
from ctypes import wintypes
from threading import Event, Thread


_USER32 = ctypes.WinDLL("user32", use_last_error=True)
_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012
_HOTKEY_ID = 1
_MODIFIERS = 0x0001 | 0x0002 | 0x4000  # Alt + Ctrl + no auto-repeat
_VK_F11 = 0x7A


def _bind(library, name, restype, *arguments):
    call = getattr(library, name)
    call.restype = restype
    call.argtypes = arguments
    return call


_register = _bind(_USER32, "RegisterHotKey", wintypes.BOOL, wintypes.HWND, ctypes.c_int,
                  wintypes.UINT, wintypes.UINT)
_unregister = _bind(_USER32, "UnregisterHotKey", wintypes.BOOL, wintypes.HWND, ctypes.c_int)
_peek = _bind(_USER32, "PeekMessageW", wintypes.BOOL, ctypes.POINTER(wintypes.MSG),
              wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT)
_message = _bind(_USER32, "GetMessageW", ctypes.c_int, ctypes.POINTER(wintypes.MSG),
                 wintypes.HWND, wintypes.UINT, wintypes.UINT)
_post = _bind(_USER32, "PostThreadMessageW", wintypes.BOOL, wintypes.DWORD, wintypes.UINT,
              wintypes.WPARAM, wintypes.LPARAM)
_thread_id = _bind(_KERNEL32, "GetCurrentThreadId", wintypes.DWORD)


class GlobalStopHotkey:
    def __init__(self, stopped: Event, on_stop: Callable[[], None] | None = None):
        self.stopped = stopped
        self.on_stop = on_stop
        self.registered = False
        self.error_code = 0
        self._ready = Event()
        self._thread = Thread(target=self._listen, name="global-stop", daemon=True)
        self._id = 0

    def __enter__(self):
        self._thread.start()
        self._ready.wait()
        if not self.registered and self.on_stop is None:
            logging.warning("Global stop shortcut unavailable (Win32 %d), Ctrl+C remains active", self.error_code)
        return self

    def __exit__(self, *_):
        if self._thread.is_alive():
            _post(self._id, _WM_QUIT, 0, 0)
        self._thread.join(timeout=2)

    def _request_stop(self) -> None:
        if not self.stopped.is_set():
            self.stopped.set()
            if self.on_stop is not None:
                self.on_stop()

    def _listen(self):
        try:
            self._id = _thread_id()
            message = wintypes.MSG()
            _peek(ctypes.byref(message), None, 0, 0, 0)
            self.registered = bool(_register(None, _HOTKEY_ID, _MODIFIERS, _VK_F11))
            if not self.registered:
                self.error_code = ctypes.get_last_error()
        finally:
            self._ready.set()
        if not self.registered:
            return
        try:
            while (result := _message(ctypes.byref(message), None, 0, 0)) > 0:
                if message.message == _WM_HOTKEY and message.wParam == _HOTKEY_ID:
                    self._request_stop()
            if result < 0:
                self._request_stop()
        finally:
            _unregister(None, _HOTKEY_ID)
