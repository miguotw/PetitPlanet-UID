"""Restore the official client's display preferences before an automatic launch."""

import json
import re
import winreg


_PREFERENCES = r"Software\miHoYo\PetitPlanet"
_WIDTH, _HEIGHT = 1280, 720
_WINDOW_X, _WINDOW_Y = 100, 100
_DISPLAY = 1
_WINDOWED = 3
_GAME_SETTINGS = "GeneralLocalData_22_v1_h417940457"
_GAME_RESOLUTION_KEY = 21
_GAME_RESOLUTION_1280_720 = 16
_RESOLUTION_ITEM = re.compile(rb'(\{\s*"key"\s*:\s*21\s*,\s*"value"\s*:\s*)-?[0-9]+(?=\s*\})')


class DisplaySettingsError(OSError):
    """The startup preferences could not be written."""


def _game_resolution_override(key: winreg.HKEYType) -> bytes | None:
    try:
        raw, kind = winreg.QueryValueEx(key, _GAME_SETTINGS)
    except FileNotFoundError:
        return None
    if kind != winreg.REG_BINARY or not isinstance(raw, bytes):
        return None
    try:
        settings = json.loads(raw.rstrip(b"\0"))
    except (ValueError, RecursionError):
        return None
    items = settings.get("SaveDataItems") if isinstance(settings, dict) else None
    if not isinstance(items, list):
        return None
    resolution_items = [item for item in items if isinstance(item, dict)
                        and type(item.get("key")) is int and item["key"] == _GAME_RESOLUTION_KEY]
    if len(resolution_items) != 1:
        return None
    resolution = resolution_items[0]
    if type(resolution.get("value")) is not int or resolution["value"] == _GAME_RESOLUTION_1280_720:
        return None

    # Preserve the rest of the registry value byte-for-byte, including its trailing NUL.
    encoded_value = str(_GAME_RESOLUTION_1280_720).encode("ascii")
    updated, count = _RESOLUTION_ITEM.subn(lambda match: match[1] + encoded_value, raw)
    if count != 1:
        return None
    resolution["value"] = _GAME_RESOLUTION_1280_720
    return updated if json.loads(updated.rstrip(b"\0")) == settings else None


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
        access = winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, _PREFERENCES, 0, access) as key:
            resolution = _game_resolution_override(key)
            for name, value in values.items():
                winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, value)
            if resolution is not None:
                winreg.SetValueEx(key, _GAME_SETTINGS, 0, winreg.REG_BINARY, resolution)
    except OSError as error:
        raise DisplaySettingsError from error
    # The stored Unity display index is zero-based. The launch option is one-based.
    return ("-monitor", str(_DISPLAY), "-screen-fullscreen", "0",
            "-screen-width", str(_WIDTH), "-screen-height", str(_HEIGHT))
