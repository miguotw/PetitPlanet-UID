"""Start the desktop app with the Windows administrator token."""

import ctypes
from ctypes import wintypes
from pathlib import Path
from subprocess import list2cmdline
import sys


_SHELL32 = ctypes.WinDLL("shell32", use_last_error=True)
_is_admin = _SHELL32.IsUserAnAdmin
_is_admin.argtypes = ()
_is_admin.restype = wintypes.BOOL
_shell_execute = _SHELL32.ShellExecuteW
_shell_execute.argtypes = (wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                           wintypes.LPCWSTR, ctypes.c_int)
_shell_execute.restype = wintypes.HINSTANCE

ELEVATION_ARG = "--elevation-relaunch"


def elevate_desktop(arguments: list[str], *, relaunched: bool) -> int | None:
    """Continue on None, or return the exit status for this launcher process."""
    if _is_admin():
        return None
    if not relaunched:
        parameters = list2cmdline(["-m", "petitplanet_zero.gui", ELEVATION_ARG, *arguments])
        result = _shell_execute(None, "runas", sys.executable, parameters, str(Path.cwd()), 1)
        if result is not None and result > 32:
            return 0
    print("PetitPlanet-Zero：未取得系統管理員權限，桌面版未啟動。", file=sys.stderr)
    return 1
