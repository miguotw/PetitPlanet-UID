"""Check Win32 client coordinates against pixels from a local test window."""

import os
from uuid import uuid4

import numpy as np
from mss import MSS
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from petitplanet_zero.capture.win32 import find_windows, get_client_area


COLORS = ("#d62f73", "#2cad62", "#2865de", "#f1ba37")


class TestWindow(QWidget):
    colors = COLORS

    def paintEvent(self, event):
        painter = QPainter(self)
        width, height = self.width(), self.height()
        middle_x, middle_y = width // 2, height // 2
        regions = (
            (0, 0, middle_x, middle_y),
            (middle_x, 0, width - middle_x, middle_y),
            (0, middle_y, middle_x, height - middle_y),
            (middle_x, middle_y, width - middle_x, height - middle_y),
        )
        for rect, color in zip(regions, self.colors, strict=True):
            painter.fillRect(*rect, QColor(color))
        painter.end()


def check_frame(window, grabber, label):
    title, pid, hwnd = window.windowTitle(), os.getpid(), int(window.winId())
    assert find_windows(title, pid) == [hwnd], f"{label}: window lookup failed"
    assert not find_windows(title + "-other", pid), f"{label}: title filter failed"
    assert not find_windows(title, pid + 1), f"{label}: PID filter failed"

    area = get_client_area(hwnd)
    assert area is not None, f"{label}: missing client area"
    scale = window.devicePixelRatio()
    assert area.window_dpi == round(96 * scale), (label, area, scale)
    assert abs(area.width - window.width() * scale) <= 1, (label, area, scale)
    assert abs(area.height - window.height() * scale) <= 1, (label, area, scale)

    region = {name: getattr(area, name) for name in ("left", "top", "width", "height")}
    # Sample the outermost pixel of each edge away from the rounded window corners.
    rows = (0, area.height // 4, area.height * 3 // 4, -1)
    columns = (area.width // 4, -1, 0, area.width * 3 // 4)
    expected = [QColor(color).getRgb()[:3][::-1] for color in COLORS]
    for _ in range(10):
        pixels = np.asarray(grabber.grab(region))
        assert pixels.shape == (area.height, area.width, 4), (label, pixels.shape)
        edges = pixels[rows, columns, :3]
        if np.array_equal(edges, expected):
            break
        QTest.qWait(50)
    else:
        edge_matches = (edges == expected).all(axis=1).tolist()
        raise AssertionError(f"{label}: {area}, edge matches={edge_matches}")

    print(f"PASS {label}: {area}, Qt scale={scale:g}", flush=True)
    return area


def check_screen(screen_index, grabber, frameless, destination=None):
    screen = QApplication.screens()[screen_index]
    flags = Qt.WindowType.WindowStaysOnTopHint
    if frameless:
        flags |= Qt.WindowType.FramelessWindowHint
    window = TestWindow(f=flags)
    window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    window.setWindowTitle(f"PetitPlanet-Zero DPI probe {uuid4()}")
    window.setScreen(screen)
    desktop = screen.availableGeometry()
    window.move(desktop.x() + 60, desktop.y() + 70)
    window.resize(320, 200)
    window.show()
    label = f"{screen.name()} {'frameless' if frameless else 'windowed'}"

    try:
        QTest.qWait(130)
        initial = check_frame(window, grabber, f"{label} initial")
        window.move(desktop.x() + 100, desktop.y() + 100)
        window.resize(384, 224)
        QTest.qWait(130)
        resized = check_frame(window, grabber, f"{label} moved/resized")
        scale = window.devicePixelRatio()
        assert abs(resized.left - initial.left - 40 * scale) <= 1, (initial, resized)
        assert abs(resized.top - initial.top - 30 * scale) <= 1, (initial, resized)
        assert (resized.width, resized.height) != (initial.width, initial.height)

        hwnd = int(window.winId())
        window.showMinimized()
        QTest.qWait(100)
        assert get_client_area(hwnd) is None, f"{label}: minimized window appeared available"
        window.showNormal()
        QTest.qWait(130)
        check_frame(window, grabber, f"{label} restored after minimize")

        if destination is not None:
            target_screen = QApplication.screens()[destination]
            target = target_screen.availableGeometry()
            target_geometry = target_screen.geometry()
            target_name = target_screen.name()
            window.move(target.x() + 100, target.y() + 100)
            QTest.qWait(200)
            assert window.screen().geometry() == target_geometry, f"{label}: display did not change"
            moved = check_frame(window, grabber, f"{label} moved to {target_name}")
            assert moved != resized, f"{label}: stale client area after display change"

        window.hide()
        assert get_client_area(hwnd) is None, f"{label}: hidden window appeared available"
        window.destroy()
        assert get_client_area(hwnd) is None, f"{label}: destroyed window appeared available"
        assert not find_windows(window.windowTitle(), os.getpid()), f"{label}: lookup after destroy"
        print(f"PASS {label}: minimized, hidden and destroyed windows unavailable", flush=True)
    finally:
        window.close()


def main():
    app = QApplication([])
    if app.platformName() != "windows":
        raise RuntimeError("The probe requires the Windows desktop Qt platform")
    with MSS() as grabber:
        screen_count = len(app.screens())
        for index in range(screen_count):
            screen = app.screens()[index]
            print(f"Display {screen.name()}: Qt geometry={screen.geometry().getRect()}", flush=True)
            destination = index + 1 if index + 1 < screen_count else None
            check_screen(index, grabber, frameless=False, destination=destination)
            check_screen(index, grabber, frameless=True)


if __name__ == "__main__":
    main()
