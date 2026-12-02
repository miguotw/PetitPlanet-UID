"""Locate a Win32 window and measure its client area in screen pixels."""

import ctypes
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from ntpath import normcase, normpath
from pathlib import PureWindowsPath


_USER32 = ctypes.WinDLL("user32", use_last_error=True)
_KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ENUM_CALLBACK = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SW_RESTORE = 9


def _bind(name, result, *arguments, library=_USER32):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = arguments
    return function


_enum_windows = _bind("EnumWindows", wintypes.BOOL, _ENUM_CALLBACK, wintypes.LPARAM)
_is_window = _bind("IsWindow", wintypes.BOOL, wintypes.HWND)
_is_visible = _bind("IsWindowVisible", wintypes.BOOL, wintypes.HWND)
_is_minimized = _bind("IsIconic", wintypes.BOOL, wintypes.HWND)
_get_pid = _bind("GetWindowThreadProcessId", wintypes.DWORD, wintypes.HWND,
                 ctypes.POINTER(wintypes.DWORD))
_get_title = _bind("GetWindowTextW", ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_get_client_rect = _bind("GetClientRect", wintypes.BOOL, wintypes.HWND,
                         ctypes.POINTER(wintypes.RECT))
_client_to_screen = _bind("ClientToScreen", wintypes.BOOL, wintypes.HWND,
                          ctypes.POINTER(wintypes.POINT))
_get_dpi = _bind("GetDpiForWindow", wintypes.UINT, wintypes.HWND)
_get_foreground = _bind("GetForegroundWindow", wintypes.HWND)
_set_foreground = _bind("SetForegroundWindow", wintypes.BOOL, wintypes.HWND)
_show_async = _bind("ShowWindowAsync", wintypes.BOOL, wintypes.HWND, ctypes.c_int)
_set_thread_dpi = _bind("SetThreadDpiAwarenessContext", wintypes.HANDLE, wintypes.HANDLE)
_open_process = _bind("OpenProcess", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
                      library=_KERNEL32)
_close_handle = _bind("CloseHandle", wintypes.BOOL, wintypes.HANDLE, library=_KERNEL32)
_query_image = _bind("QueryFullProcessImageNameW", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
                     wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD), library=_KERNEL32)
_filetime_pointer = ctypes.POINTER(wintypes.FILETIME)
_get_process_times = _bind("GetProcessTimes", wintypes.BOOL, wintypes.HANDLE,
                           _filetime_pointer, _filetime_pointer, _filetime_pointer, _filetime_pointer,
                           library=_KERNEL32)


def foreground_window() -> int | None:
    return _get_foreground()


def request_foreground(hwnd: int) -> bool:
    if _is_minimized(hwnd):
        _show_async(hwnd, _SW_RESTORE)
    if foreground_window() != hwnd:
        _set_foreground(hwnd)
    return foreground_window() == hwnd and not _is_minimized(hwnd)


@dataclass(frozen=True)
class ClientArea:
    left: int
    top: int
    width: int
    height: int
    window_dpi: int


@dataclass(frozen=True)
class ProcessIdentity:
    image: str
    created: int


def executable_key(value: str) -> str:
    """Normalize a full Win32 EXE path for case-insensitive comparison."""
    path = PureWindowsPath(value)
    if not path.is_absolute() or path.suffix.lower() != ".exe" or "\0" in value:
        raise ValueError("An absolute .exe path is required")
    return normcase(normpath(path))


def process_identity(pid: int) -> ProcessIdentity | None:
    """Read the executable path and creation time using limited process query access."""
    handle = _open_process(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        return identity_from_handle(handle)
    finally:
        _close_handle(handle)


def identity_from_handle(handle: int) -> ProcessIdentity | None:
    image = ctypes.create_unicode_buffer(32768)
    length = wintypes.DWORD(len(image))
    if not _query_image(handle, 0, image, ctypes.byref(length)):
        return None
    creation, exit_time, kernel, user = (wintypes.FILETIME() for _ in range(4))
    if not _get_process_times(handle, ctypes.byref(creation), ctypes.byref(exit_time),
                              ctypes.byref(kernel), ctypes.byref(user)):
        return None
    try:
        key = executable_key(image.value)
    except ValueError:
        return None
    return ProcessIdentity(key, (creation.dwHighDateTime << 32) | creation.dwLowDateTime)


@contextmanager
def physical_coordinates():
    previous = _set_thread_dpi(_PER_MONITOR_AWARE_V2)
    if not previous:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        if not _set_thread_dpi(previous):
            raise ctypes.WinError(ctypes.get_last_error())


def find_windows(title: str, process_id: int) -> list[int]:
    """Return visible top-level windows with the exact title and owning PID."""
    if not title or process_id <= 0:
        raise ValueError("A window title and positive process ID are required")

    matches = []
    @_ENUM_CALLBACK
    def visit(hwnd, _):
        if _is_visible(hwnd) and matches_window(hwnd, title, process_id):
            matches.append(hwnd)
        return True

    if not _enum_windows(visit, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return matches


def find_window_owners(title: str) -> list[tuple[int, int]]:
    """Return visible top-level windows with the exact title and each owning PID."""
    matches = []

    @_ENUM_CALLBACK
    def visit(hwnd, _):
        if _is_visible(hwnd) and _has_title(hwnd, title):
            pid = _window_pid(hwnd)
            if pid:
                matches.append((hwnd, pid))
        return True

    if not _enum_windows(visit, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    return matches


def matches_window(hwnd: int, title: str, process_id: int) -> bool:
    """Recheck the identity of a handle before reusing it."""
    return _window_pid(hwnd) == process_id and _has_title(hwnd, title)


def _window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    return pid.value if _get_pid(hwnd, ctypes.byref(pid)) else 0


def _has_title(hwnd: int, title: str) -> bool:
    # Allow one extra code unit so a longer title cannot match by truncation.
    capacity = len(title.encode("utf-16-le")) // 2 + 2
    buffer = ctypes.create_unicode_buffer(capacity)
    return bool(_get_title(hwnd, buffer, capacity) and buffer.value == title)


def get_client_area(hwnd: int) -> ClientArea | None:
    """Return the current client area, or None if the window is unavailable."""
    with physical_coordinates():
        if not _is_window(hwnd) or not _is_visible(hwnd) or _is_minimized(hwnd):
            return None

        rect = wintypes.RECT()
        if not _get_client_rect(hwnd, ctypes.byref(rect)):
            return None

        origin = wintypes.POINT(rect.left, rect.top)
        end = wintypes.POINT(rect.right, rect.bottom)
        if not (_client_to_screen(hwnd, ctypes.byref(origin))
                and _client_to_screen(hwnd, ctypes.byref(end))):
            return None

        width = end.x - origin.x
        height = end.y - origin.y
        dpi = _get_dpi(hwnd)
        if width <= 0 or height <= 0 or not dpi or _is_minimized(hwnd) or not _is_visible(hwnd):
            return None
        return ClientArea(origin.x, origin.y, width, height, dpi)
