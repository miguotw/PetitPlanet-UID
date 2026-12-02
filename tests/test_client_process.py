from threading import Event

from petitplanet_zero.capture.win32 import ProcessIdentity
from petitplanet_zero.client_process import ClientEvent, ClientWatchdog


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
