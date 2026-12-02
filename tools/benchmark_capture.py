"""Compare synchronous capture of the same Windows test window."""

import argparse
from collections import Counter
from contextlib import ExitStack
from time import perf_counter, sleep

import cv2
import numpy as np
from mss import MSS
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from check_win32_capture import COLORS, TestWindow
from petitplanet_zero.capture.win32 import get_client_area


INTERVAL = 0.100
PAINT_LEAD = 0.040
WARMUP = 5


def wait_until(deadline):
    # Let Qt process events, then use a high-resolution sleep near the deadline.
    remaining_ms = int((deadline - perf_counter()) * 1000)
    QTest.qWait(max(0, remaining_ms - 16))
    sleep(max(0, deadline - perf_counter()))


def sample(window, grab, area, changing, count):
    session = "changing" if changing else "static"
    rows = (0, area.height // 4, area.height * 3 // 4, -1)
    columns = (area.width // 4, -1, 0, area.width * 3 // 4)
    window.colors = COLORS
    window.repaint()
    expected = [QColor(color).getRgb()[:3][::-1] for color in COLORS]
    previous_marker = None
    measurements, starts = [], []
    outcomes = Counter()
    first_error = None
    deadline = perf_counter() + INTERVAL

    for number in range(count + WARMUP):
        wait_until(deadline - PAINT_LEAD)
        if changing:
            # A unique top-left marker makes cached or stale frames detectable.
            previous_marker = expected[0]
            color = f"#{0x460000 + number:06x}"
            window.colors = (color, *COLORS[1:])
            window.repaint()
            expected[0] = QColor(color).getRgb()[:3][::-1]
        wait_until(deadline)
        start = perf_counter()
        try:
            frame = grab()
        except Exception as error:
            first_error = first_error or repr(error)
            outcome = "error"
        else:
            latency = (perf_counter() - start) * 1000
            if frame is None:
                outcome = "empty"
            elif frame.shape != (area.height, area.width, 3):
                outcome = "shape"
            else:
                markers = frame[rows, columns]
                if np.array_equal(markers, expected):
                    outcome = "valid"
                    if number >= WARMUP:
                        measurements.append(latency)
                elif (previous_marker is not None and np.array_equal(markers[0], previous_marker)
                      and np.array_equal(markers[1:], expected[1:])):
                    outcome = "previous_marker"
                else:
                    outcome = "marker"
        if number >= WARMUP:
            starts.append(start)
            outcomes[outcome] += 1
        deadline += INTERVAL

    cadence = f"{np.median(np.diff(starts)) * 1000:.2f} ms" if len(starts) > 1 else "n/a"
    print(f"  {session}: {dict(outcomes)}, median interval={cadence}", flush=True)
    if first_error:
        print(f"    first capture error: {first_error}", flush=True)
    if measurements:
        p50, p95, p99 = np.percentile(measurements, (50, 95, 99))
        print(
            f"    capture ms: mean={np.mean(measurements):.3f}, P50={p50:.3f}, "
            f"P95={p95:.3f}, P99={p99:.3f}, max={max(measurements):.3f}",
            flush=True,
        )
    return outcomes["valid"] == count


def main():
    import dxcam

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screen", type=int, default=0, help="Qt screen index")
    parser.add_argument("--device", type=int, default=0, help="DXcam device index")
    parser.add_argument("--output", type=int, default=0, help="DXcam output index for the same screen")
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--dxcam-first", action="store_true", help="Reverse backend order")
    args = parser.parse_args()
    if not 2 <= args.samples <= 65531:
        parser.error("--samples must be between 2 and 65531")

    app = QApplication([])
    screen = app.screens()[args.screen]
    window = TestWindow(f=Qt.WindowType.WindowStaysOnTopHint)
    window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    window.setWindowTitle("PetitPlanet-Zero capture benchmark")
    window.setScreen(screen)
    desktop = screen.availableGeometry()
    window.move(desktop.x() + 60, desktop.y() + 70)
    window.resize(1024, 576)
    window.show()
    QTest.qWait(200)

    try:
        area = get_client_area(int(window.winId()))
        if area is None:
            raise RuntimeError("Could not measure the test window")
        with ExitStack() as stack:
            mss = stack.enter_context(MSS())
            monitor = next(
                (m for m in mss.monitors[1:]
                 if m["left"] <= area.left and m["top"] <= area.top
                 and area.left + area.width <= m["left"] + m["width"]
                 and area.top + area.height <= m["top"] + m["height"]),
                None,
            )
            if monitor is None:
                raise RuntimeError("The test window must fit within one display")
            mss_region = {key: getattr(area, key) for key in ("left", "top", "width", "height")}
            left, top = area.left - monitor["left"], area.top - monitor["top"]
            dx_region = (left, top, left + area.width, top + area.height)
            print(f"{screen.name()} {screen.refreshRate():g} Hz: {area}, "
                  f"DXcam device={args.device} output={args.output}", flush=True)
            def grab_mss():
                return cv2.cvtColor(np.asarray(mss.grab(mss_region)), cv2.COLOR_BGRA2BGR)

            grabs = [("MSS + BGRA-to-BGR", grab_mss)]
            results = []
            try:
                camera = stack.enter_context(dxcam.create(
                    device_idx=args.device, output_idx=args.output, region=dx_region, output_color="BGR",
                ))
            except Exception as error:
                print(f"DXcam DXGI initialization failed: {error!r}", flush=True)
                results.append(False)
            else:
                grabs.append(("DXcam DXGI BGR (cache allowed)", lambda: camera.grab(new_frame_only=False)))
            if args.dxcam_first:
                grabs.reverse()
            for name, grab in grabs:
                print(name, flush=True)
                for changing in (False, True):
                    results.append(sample(window, grab, area, changing, args.samples))
    finally:
        window.close()
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
