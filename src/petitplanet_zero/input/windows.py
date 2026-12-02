"""Send a normal Windows click to a recently verified foreground client."""

import ctypes
from collections.abc import Callable
from ctypes import wintypes

from ..capture.win32 import (
    ClientArea, ProcessIdentity, foreground_window, get_client_area, matches_window,
    physical_coordinates, process_identity, request_foreground,
)
from .control import InputInterrupted


class _MouseInput(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG), ("data", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Input(ctypes.Structure):
    _fields_ = [("kind", wintypes.DWORD), ("mouse", _MouseInput)]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_set_cursor = _user32.SetCursorPos
_set_cursor.argtypes = (ctypes.c_int, ctypes.c_int)
_set_cursor.restype = wintypes.BOOL
_window_at = _user32.WindowFromPoint
_window_at.argtypes = (wintypes.POINT,)
_window_at.restype = wintypes.HWND
_ancestor = _user32.GetAncestor
_ancestor.argtypes = (wintypes.HWND, wintypes.UINT)
_ancestor.restype = wintypes.HWND
_send = _user32.SendInput
_send.argtypes = (wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int)
_send.restype = wintypes.UINT


def activate_client(title: str, hwnd: int, owner: tuple[int, ProcessIdentity],
                    cancelled: Callable[[], bool]) -> bool:
    pid, identity = owner
    if cancelled() or not matches_window(hwnd, title, pid) or process_identity(pid) != identity or cancelled():
        return False
    return request_foreground(hwnd)


def click_client(title: str, hwnd: int, owner: tuple[int, ProcessIdentity], area: ClientArea,
                 point: tuple[int, int], cancelled: Callable[[], bool]) -> None:
    pid, identity = owner
    x, y = point
    if (cancelled() or foreground_window() != hwnd or not matches_window(hwnd, title, pid)
            or process_identity(pid) != identity or get_client_area(hwnd) != area
            or not (0 <= x < area.width and 0 <= y < area.height)):
        raise InputInterrupted
    screen = wintypes.POINT(area.left + x, area.top + y)
    with physical_coordinates():
        if _ancestor(_window_at(screen), 2) != hwnd or not _set_cursor(screen.x, screen.y):
            raise InputInterrupted
        if (cancelled() or foreground_window() != hwnd or _ancestor(_window_at(screen), 2) != hwnd
                or get_client_area(hwnd) != area):
            raise InputInterrupted
        events = (_Input * 2)(_Input(mouse=_MouseInput(flags=0x0002)), _Input(mouse=_MouseInput(flags=0x0004)))
        sent = _send(2, events, ctypes.sizeof(_Input))
        if sent == 1:
            _send(1, ctypes.byref(events[1]), ctypes.sizeof(_Input))
        if sent != 2:
            raise InputInterrupted
