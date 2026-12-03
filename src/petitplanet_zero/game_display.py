"""Restore the official client's display preferences before an automatic launch."""

import winreg


_PREFERENCES = r"Software\miHoYo\PetitPlanet"
_WIDTH, _HEIGHT = 1280, 720
_WINDOW_X, _WINDOW_Y = 100, 100
_DISPLAY = 1
_WINDOWED = 3


class DisplaySettingsError(OSError):
    """The startup preferences could not be written."""


def prepare_game_display() -> tuple[str, ...]:
    values = {
        "Screenmanager Resolution Width_h182942802": _WIDTH,
        "Screenmanager Resolution Height_h2627697771": _HEIGHT,
        "Screenmanager Resolution Window Width_h2524650974": _WIDTH,
        "Screenmanager Resolution Window Height_h1684712807": _HEIGHT,
        "Screenmanager Resolution Use Native_h1405027254": 0,
        "Screenmanager Fullscreen mode_h3630240806": _WINDOWED,
        "UnitySelectMonitor_h17969598": _DISPLAY - 1,
        "Screenmanager Window Position X_h4088080503": _WINDOW_X,
        "Screenmanager Window Position Y_h4088080502": _WINDOW_Y,
    }
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _PREFERENCES, 0, winreg.KEY_SET_VALUE) as key:
            for name, value in values.items():
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, value)
    except OSError as error:
        raise DisplaySettingsError from error
    # The stored Unity display index is zero-based. The launch option is one-based.
    return ("-monitor", str(_DISPLAY), "-screen-fullscreen", "0",
            "-screen-width", str(_WIDTH), "-screen-height", str(_HEIGHT))
