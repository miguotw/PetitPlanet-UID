from threading import Event
from unittest.mock import MagicMock

import pytest

from petitplanet_zero import client_process, game_display
from petitplanet_zero.capture.win32 import ProcessIdentity
from petitplanet_zero.client_process import ClientEvent, ClientProcess, ClientWatchdog


class Client:
    def __init__(self, owners):
        self.active = owners
        self.actions = []

    def owners(self):
        return self.active

    def launch(self, cancelled):
        assert not cancelled()
        self.actions.append("launch")
        return True

    def terminate(self, owner, cancelled):
        assert not cancelled()
        self.actions.append(owner)
        return True


def test_watchdog_terminates_only_the_unique_unknown_owner_then_relaunches():
    owner = (10, ProcessIdentity("game.exe", 1))
    other = (20, ProcessIdentity("game.exe", 2))
    client = Client((owner,))
    watchdog = ClientWatchdog(client, Event().is_set)
    assert watchdog.tick(0, owner) is None
    assert watchdog.tick(59.9, owner) is None
    client.active = (owner, other)
    assert watchdog.tick(61, owner) is None
    client.active = (owner,)
    assert watchdog.tick(62, owner) == ClientEvent.TERMINATED
    client.active = ()
    assert watchdog.tick(63, None) is None
    assert watchdog.tick(66, None) == ClientEvent.LAUNCHED
    assert client.actions == [owner, "launch"]


def test_recognized_screen_resets_unknown_timer_and_stop_blocks_restart():
    owner = (10, ProcessIdentity("game.exe", 1))
    client = Client((owner,))
    stop = Event()
    watchdog = ClientWatchdog(client, stop.is_set)
    assert watchdog.tick(0, owner) is None
    assert watchdog.tick(50, None) is None
    assert watchdog.tick(70, owner) is None
    client.active = None
    assert watchdog.tick(100, None) is None
    client.active = ()
    assert watchdog.tick(101, None) is None
    stop.set()
    assert watchdog.tick(105, None) is None
    assert client.actions == []


def test_auto_launch_and_recovery_restore_petit_planet_display_before_spawn(monkeypatch):
    path = r"C:\Games\PetitPlanet.exe"
    client = ClientProcess(path)
    owner = (10, ProcessIdentity(client.image, 1))
    active = ()
    actions = []
    settings = []
    key = MagicMock()
    raw = b'{"SaveDataItems":[{"key":21,"value":7},{"key":403,"value":1}]}\0'

    def open_settings(root, subkey, reserved, access):
        assert (root, subkey, reserved, access) == (
            game_display.winreg.HKEY_CURRENT_USER, r"Software\miHoYo\PetitPlanet", 0,
            game_display.winreg.KEY_QUERY_VALUE | game_display.winreg.KEY_SET_VALUE)
        actions.append("settings")
        settings.append({})
        return key

    def write_setting(handle, name, reserved, kind, value):
        assert handle is key.__enter__.return_value
        expected_kind = game_display.winreg.REG_BINARY if name == game_display._GAME_SETTINGS else game_display.winreg.REG_DWORD
        assert reserved == 0 and kind == expected_kind
        settings[-1][name] = value

    def spawn(args, *, cwd):
        assert actions[-1] == "settings"
        assert cwd == client.path.parent
        assert args == [path, "-monitor", "1", "-screen-fullscreen", "0", "-screen-width", "1280",
                        "-screen-height", "720"]
        actions.append("spawn")

    monkeypatch.setattr(client, "owners", lambda: active)
    monkeypatch.setattr(game_display.winreg, "CreateKeyEx", open_settings)
    monkeypatch.setattr(game_display.winreg, "QueryValueEx", lambda _, name: (raw, game_display.winreg.REG_BINARY)
                        if name == game_display._GAME_SETTINGS else pytest.fail("unexpected registry read"))
    monkeypatch.setattr(game_display.winreg, "SetValueEx", write_setting)
    monkeypatch.setattr(client_process, "Popen", spawn)
    watchdog = ClientWatchdog(client, Event().is_set)
    assert watchdog.tick(0, None) is None
    assert watchdog.tick(3, None) == ClientEvent.LAUNCHED
    active = (owner,)
    assert watchdog.tick(4, None) is None
    active = ()
    assert watchdog.tick(5, None) is None
    assert watchdog.tick(11, None) == ClientEvent.LAUNCHED

    assert actions == ["settings", "spawn", "settings", "spawn"]
    assert settings[0] == settings[1] == {
        "Screenmanager Resolution Width_h182942802": 1280,
        "Screenmanager Resolution Height_h2627697771": 720,
        "Screenmanager Resolution Window Width_h2524650974": 1280,
        "Screenmanager Resolution Window Height_h1684712807": 720,
        "Screenmanager Resolution Use Native_h1405027254": 0,
        "Screenmanager Fullscreen mode_h3630240806": 3,
        "UnitySelectMonitor_h17969598": 0,
        "Screenmanager Window Position X_h4088080503": 100,
        "Screenmanager Window Position Y_h4088080502": 100,
        "GeneralLocalData_22_v1_h417940457": raw.replace(b'"value":7', b'"value":16'),
    }


@pytest.mark.parametrize("raw", [
    None,
    b"not JSON\0",
    b'{"SaveDataItems":[{"key":21,"value":16}]}\0',
    b'{"SaveDataItems":[{"key":21,"value":7},{"key":21,"value":9}]}\0',
    b'{"SaveDataItems":[{"key":21,"value":"7"}]}\0',
])
def test_game_resolution_does_not_overwrite_missing_current_or_unrecognized_settings(monkeypatch, raw):
    def read_value(_key, _name):
        if raw is None:
            raise FileNotFoundError
        return raw, game_display.winreg.REG_BINARY

    monkeypatch.setattr(game_display.winreg, "QueryValueEx", read_value)
    assert game_display._game_resolution_override(MagicMock()) is None


@pytest.mark.parametrize("executable", ["PetitPlanet.exe", "DesktopEntry-Test.exe"])
def test_launch_does_not_touch_preferences_for_running_or_other_clients(monkeypatch, executable):
    client = ClientProcess(rf"C:\Games\{executable}")
    owner = (10, ProcessIdentity(client.image, 1))
    monkeypatch.setattr(client, "owners", lambda: (owner,) if executable == "PetitPlanet.exe" else ())
    monkeypatch.setattr(client_process, "prepare_game_display", lambda: pytest.fail("unexpected registry write"))
    monkeypatch.setattr(client_process, "Popen", lambda args, **_: args)
    assert client.launch(lambda: False) == (executable != "PetitPlanet.exe")


def test_watchdog_waits_to_retry_when_display_settings_fail(monkeypatch):
    client = ClientProcess(r"C:\Games\PetitPlanet.exe")
    monkeypatch.setattr(client, "owners", lambda: ())
    monkeypatch.setattr(client_process, "Popen", lambda *_args, **_kwargs: pytest.fail("unexpected launch"))

    def unavailable():
        raise game_display.DisplaySettingsError

    monkeypatch.setattr(client_process, "prepare_game_display", unavailable)
    watchdog = ClientWatchdog(client, Event().is_set)
    assert watchdog.tick(0, None) is None
    assert watchdog.tick(3, None) == ClientEvent.DISPLAY_SETTINGS_FAILED
    assert watchdog.tick(10, None) is None
    assert watchdog.tick(11, None) == ClientEvent.DISPLAY_SETTINGS_FAILED
