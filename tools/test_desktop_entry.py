"""Run the production desktop monitor against an isolated Windows test client."""

import argparse
import ctypes
import os
from ctypes import wintypes
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

import yaml
from PIL import Image, ImageDraw
from PySide6.QtWidgets import QApplication

from petitplanet_zero.capture.win32 import find_window_owners, foreground_window
from petitplanet_zero.client_process import ClientProcess
from petitplanet_zero.fsm import State
from petitplanet_zero.gui import MonitorWindow
from petitplanet_zero.input.hotkey import _HOTKEY_ID, _WM_HOTKEY, _post
from petitplanet_zero.simulation import _font


ROOT = Path(__file__).resolve().parents[1]
_foreground = ctypes.WinDLL("user32").SetForegroundWindow
_foreground.argtypes = (wintypes.HWND,)
_foreground.restype = wintypes.BOOL


def _fixtures(directory: Path) -> None:
    for screen in ("home", "dialog", "progress", "in_game", "unknown"):
        image = Image.new("RGB", (1280, 720), (48, 83, 115))
        draw = ImageDraw.Draw(image)
        if screen == "home":
            draw.text((640, 515), "Asia", (255, 255, 255), font=_font(), anchor="mm")
            draw.text((640, 587), "開始遊戲", (255, 255, 255), font=_font(), anchor="mm")
        elif screen == "dialog":
            draw.rectangle((385, 333, 886, 533), fill=(220, 210, 190))
            draw.rounded_rectangle((650, 420, 849, 469), 19, fill=(45, 40, 35))
            draw.line([(665, 437), (673, 446), (685, 434)], fill=(250, 245, 230), width=7)
        elif screen == "progress":
            draw.rectangle((454, 599, 830, 616), fill=(9, 17, 26))
            draw.line((454, 608, 654, 608), fill=(253, 219, 60), width=7)
            draw.ellipse((644, 598, 664, 618), fill=(253, 219, 60))
        elif screen == "in_game":
            draw.text((240, 72), "已進入遊戲", (255, 255, 255), font=_font(), anchor="mm")
        image.save(directory / f"{screen}.png")

    config = ROOT / "config"
    rois = yaml.safe_load((config / "roi.asia.prelaunch.yaml").read_text(encoding="utf-8"))
    rois["rois"]["game"] = {"bounds": [0.1, 0.03, 0.2, 0.13]}
    rules = yaml.safe_load((config / "states.asia.prelaunch.yaml").read_text(encoding="utf-8"))
    rules["rules"].append({"state": "IN_GAME", "roi": "game", "text": ["已進入遊戲"]})
    (directory / "roi.yaml").write_text(yaml.safe_dump(rois, allow_unicode=True), encoding="utf-8")
    (directory / "states.yaml").write_text(yaml.safe_dump(rules, allow_unicode=True), encoding="utf-8")
    (directory / "schedule.yaml").write_text(
        'timezone: "+00:00"\nmonitor_at: 2000-01-01 00:00:00\nopening_at: 2000-01-01 00:01:00\n', encoding="utf-8"
    )


class Scenario:
    def __init__(self, app: QApplication, directory: Path, name: str):
        self.app = app
        self.directory = directory
        self.title = f"PetitPlanet-Zero Desktop Test {uuid4().hex[:8]}"
        self.exe = directory / f"DesktopEntry-{uuid4().hex}.exe"
        self.journal = directory / "events.txt"
        self.window = None
        (directory / "scenario.txt").write_text(f"{self.title}|{name}", encoding="utf-8")
        compiler = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        run([str(compiler), "/nologo", "/target:winexe", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
             f"/out:{self.exe}", str(Path(__file__).with_name("desktop_entry_fixture.cs"))], check=True)
        self.client = ClientProcess(str(self.exe))
        _fixtures(directory)

    def show_monitor(self):
        directory = self.directory
        self.window = MonitorWindow(self.title, directory / "roi.yaml", directory / "states.yaml",
                                    schedule_path=directory / "schedule.yaml", dotenv_path=directory / "test.env",
                                    executable=str(self.exe))
        self.window.banner_switch.setChecked(False)
        self.window.sound_switch.setChecked(False)
        self.window.move(1040, 60)
        self.window.show()
        self.app.processEvents()
        return self.window

    def events(self):
        if not self.journal.exists():
            return []
        return [line.split("|") for line in self.journal.read_text(encoding="utf-8").splitlines()
                if line.count("|") == 3]

    def wait(self, description, condition, timeout=10):
        end = monotonic() + timeout
        while monotonic() < end:
            self.app.processEvents()
            result = condition()
            if result:
                return result
            sleep(0.03)
        log = self.window.events.toPlainText() if self.window else ""
        raise AssertionError(f"Timed out waiting for {description}\n{log}\nFixture events: {self.events()}")

    def stay(self, seconds):
        deadline = monotonic() + seconds
        self.wait("observation interval", lambda: monotonic() >= deadline, timeout=seconds + 2)

    def focus(self, hwnd):
        _foreground(hwnd)
        self.wait("target foreground", lambda: foreground_window() == hwnd)

    def cleanup(self):
        if self.window:
            self.window.close()
            self.wait("monitor closure", lambda: self.window._worker is None)
        self.stop_fixture()

    def stop_fixture(self):
        owners = self.client.owners()
        if owners:
            assert len(owners) == 1 and self.client.terminate(owners[0], lambda: False)
            self.wait("isolated test executable exit", lambda: self.client.owners() == ())

    def expect_entry(self, timeout):
        self.wait("confirmed IN_GAME", lambda: self.window._entry_completed, timeout)
        self.wait("monitor stopped after success", lambda: self.window._worker is None)
        assert self.window.state.text() == State.IN_GAME
        self.stay(0.5)
        events = self.events()
        assert [event[1] for event in events if event[0] in ("click", "bad_click")] == ["start", "confirm", "start"], events


def _focus_and_entry(scenario):
    assert scenario.client.launch(lambda: False)
    hwnd, _ = scenario.wait("Mock Client window", lambda: find_window_owners(scenario.title))[0]
    window = scenario.show_monitor()
    scenario.focus(int(window.winId()))
    window.start_button.click()
    scenario.wait("automatic switch to the client foreground", lambda: foreground_window() == hwnd)
    scenario.expect_entry(20)


def _recovery(scenario):
    window = scenario.show_monitor()
    window.start_button.click()
    scenario.expect_entry(100)
    events = scenario.events()
    launches = [event for event in events if event[0] == "launch"]
    assert len(launches) == 3 and len({event[2] for event in launches}) == 3, events
    assert any(event[:3] == ["exit", "unexpected", launches[0][2]] for event in events)
    unknown = next(event for event in events if event[:3] == ["screen", "unknown", launches[1][2]])
    assert int(launches[2][3]) - int(unknown[3]) >= 60 * 10_000_000
    assert "未知畫面持續 60 秒" in window.events.toPlainText()


def _emergency(scenario):
    assert scenario.client.launch(lambda: False)
    scenario.wait("Mock Client window", lambda: find_window_owners(scenario.title))
    window = scenario.show_monitor()
    scenario.focus(int(window.winId()))
    window.start_button.click()
    scenario.wait("progress before emergency stop", lambda: window.state.text() == State.PROGRESS)
    assert window._hotkey.registered, f"Ctrl+Alt+F11 unavailable (Win32 {window._hotkey.error_code})"
    assert _post(window._hotkey._id, _WM_HOTKEY, _HOTKEY_ID, 0)
    scenario.wait("emergency completion", lambda: window._worker is None and window.state.text() == State.STOPPED)
    assert window.detail.text() == "已緊急停止"
    scenario.wait("client home after emergency stop", lambda: any(
        event[:2] == ["screen", "home"] for event in scenario.events()))
    scenario.stay(0.5)
    scenario.stop_fixture()
    scenario.stay(4)
    assert scenario.client.owners() == ()
    assert not any(event[0] in ("click", "bad_click") for event in scenario.events())


def main() -> int:
    actions = {"entry": _focus_and_entry, "emergency": _emergency, "recovery": _recovery}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=(*actions, "all"), default="all")
    selected = parser.parse_args().scenario
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    temp_root = ROOT / ".temp"
    temp_root.mkdir(exist_ok=True)
    for name, action in actions.items():
        if selected not in ("all", name):
            continue
        with TemporaryDirectory(dir=temp_root, prefix="desktop-entry-") as folder:
            directory = Path(folder).resolve()
            assert directory.parent == temp_root.resolve()
            scenario = Scenario(app, directory, name)
            try:
                action(scenario)
            finally:
                scenario.cleanup()
            print(f"PASS desktop {name}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
