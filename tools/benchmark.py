"""Measure the local MSS-to-state pipeline on a synthetic Windows window."""

import argparse
import ctypes
import os
from collections import Counter, defaultdict
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
from mss import MSS
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget

from benchmark_capture import wait_until
from benchmark_ocr import PROFILES, make_engine, make_samples, report_latency, warm_engine
from petitplanet_zero.capture.win32 import get_client_area


MOCK_TEXT = {"MAINTENANCE": "伺服器維護中", "READY": "伺服器已開放"}
ROI_OFFSET = 64
TICKS_PER_CHANGE = 5
INTERVAL = 0.100
REFRESH = 1.0
MIN_CONFIDENCE = 0.80
STAGE_LIMITS = {"Capture": 20, "ROI preprocessing": 10, "OCR": 100, "Mock FSM": 5}


class MockWindow(QWidget):
    def __init__(self, samples):
        super().__init__(f=Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle("PetitPlanet-Zero pipeline benchmark")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.images = {}
        for state, pixels in samples.items():
            height, width, _ = pixels.shape
            self.images[state] = QImage(
                pixels.tobytes(), width, height, width * 3, QImage.Format.Format_RGB888,
            ).copy()
        self.state = "MAINTENANCE"

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), Qt.GlobalColor.darkGray)
        image = self.images[self.state]
        image.setDevicePixelRatio(self.devicePixelRatio())
        painter.drawImage(ROI_OFFSET, ROI_OFFSET, image)
        painter.end()


def classify(output):
    if output.txts is None or min(output.scores, default=0.0) < MIN_CONFIDENCE:
        return None
    text = "".join("".join(part.split()) for part in output.txts)
    return next((state for state, phrase in MOCK_TEXT.items() if text == phrase), None)


def benchmark(window, grabber, engine, region, roi, trials, gated):
    dwm_flush = ctypes.WinDLL("dwmapi").DwmFlush
    dwm_flush.argtypes = ()
    dwm_flush.restype = ctypes.c_long
    window.state = "MAINTENANCE"
    window.repaint()
    QTest.qWait(150)
    initial_roi = cv2.cvtColor(np.asarray(grabber.grab(region))[roi], cv2.COLOR_BGRA2GRAY)
    if classify(engine(initial_roi)) != window.state:
        raise RuntimeError("The captured starting ROI did not match the mock window")

    metrics = defaultdict(list)
    counts = Counter()
    confirmation_ticks = Counter()
    confirmed, candidate = window.state, None
    previous = None
    last_ocr = float("-inf")
    event_count, event_start = 0, None
    event_samples = 0
    last_sample = None
    missed = 0
    initial_deadline = perf_counter() + INTERVAL
    transition_ticks = trials * TICKS_PER_CHANGE
    stable_ticks = round(2 * REFRESH / INTERVAL)

    for tick in range(transition_ticks + stable_ticks):
        deadline = initial_deadline + tick * INTERVAL
        # Change on a deterministic spread of offsets within the last sampling interval.
        if tick < transition_ticks and tick % TICKS_PER_CHANGE == 1:
            if event_start is not None:
                missed += 1
            offset = (7 + (event_count * 37) % 85) / 1000
            wait_until(deadline - INTERVAL + offset)
            window.state = "READY" if window.state == "MAINTENANCE" else "MAINTENANCE"
            event_start = perf_counter()
            event_samples = 0
            window.repaint()
            if dwm_flush() != 0:
                raise RuntimeError("DwmFlush failed after painting the mock transition")
            event_count += 1

        wait_until(deadline)
        start = perf_counter()
        if event_start is not None:
            event_samples += 1
            if event_samples == 1:
                metrics["Mock transition to first sample"].append((start - event_start) * 1000)
        if last_sample is not None:
            metrics["Sampling interval"].append((start - last_sample) * 1000)
        last_sample = start
        frame = grabber.grab(region)
        captured = perf_counter()
        gray = cv2.cvtColor(np.asarray(frame)[roi], cv2.COLOR_BGRA2GRAY)
        changed = previous is None or cv2.countNonZero(cv2.absdiff(previous, gray)) > 0
        previous = gray
        prepared = perf_counter()
        metrics["Capture"].append((captured - start) * 1000)
        metrics["ROI preprocessing"].append((prepared - captured) * 1000)

        if not gated:
            reason = "always"
        elif changed:
            reason = "changed"
        elif candidate is not None:
            reason = "confirm"
        elif start - last_ocr >= REFRESH:
            reason = "refresh"
        else:
            counts["skipped"] += 1
            continue

        counts[reason] += 1
        last_ocr = start
        ocr_start = perf_counter()
        output = engine(gray)
        recognized = perf_counter()
        metrics["OCR"].append((recognized - ocr_start) * 1000)

        observation = classify(output)
        previously_confirmed = confirmed
        if observation is None or observation == confirmed:
            candidate = None
        elif observation == candidate:
            confirmed, candidate = observation, None
        else:
            candidate = observation
        checked = perf_counter()
        metrics["Mock FSM"].append((checked - recognized) * 1000)
        if confirmed == previously_confirmed:
            continue
        if event_start is None or confirmed != window.state:
            raise RuntimeError(f"Unexpected confirmation of {confirmed} while displaying {window.state}")
        elapsed = (checked - event_start) * 1000
        confirmation_ticks[event_samples] += 1
        metrics["Mock transition to confirmation"].append(elapsed)
        if confirmed == "READY":
            metrics["READY transition to confirmation"].append(elapsed)
        event_start = None

    missed += event_start is not None
    print(f"{'On-change' if gated else 'Always OCR'}: {event_count - missed}/{event_count} confirmed; "
          f"OCR scheduling {dict(counts)}", flush=True)
    print(f"Confirmation by sample number: {dict(sorted(confirmation_ticks.items()))}", flush=True)
    for label, durations in metrics.items():
        report_latency(label, durations)
    for label, limit in STAGE_LIMITS.items():
        print(f"{label} > {limit:g} ms: {sum(ms > limit for ms in metrics[label])}/{len(metrics[label])}",
              flush=True)
    return missed == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trials", type=int, default=40, help="Transitions per OCR scheduling mode")
    parser.add_argument("--mode", choices=("both", "always", "on-change"), default="both")
    args = parser.parse_args()
    if args.trials < 2:
        parser.error("--trials must be at least 2")

    profile = PROFILES[0]
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    samples = make_samples(fonts, tuple(MOCK_TEXT.values()), (profile,))
    fixture = dict(zip(MOCK_TEXT, (sample.pixels for sample in samples if sample.expected), strict=True))
    engine = make_engine("v6-small", threads=2, box_thresh=0.70)
    warm_engine(engine, fixture["MAINTENANCE"])

    app = QApplication([])
    window = MockWindow(fixture)
    screen = app.primaryScreen()
    window.setScreen(screen)
    desktop = screen.availableGeometry()
    window.move(desktop.x() + 60, desktop.y() + 70)
    window.resize(1024, 576)
    window.show()
    QTest.qWait(200)
    try:
        area = get_client_area(int(window.winId()))
        if area is None:
            raise RuntimeError("Could not measure the mock window")
        offset = round(ROI_OFFSET * window.devicePixelRatio())
        _, width, height, *_ = profile
        if offset + width > area.width or offset + height > area.height:
            raise RuntimeError("The fixture ROI must fit inside the mock window")
        roi = np.s_[offset:offset + height, offset:offset + width]
        region = {key: getattr(area, key) for key in ("left", "top", "width", "height")}
        print(f"{screen.name()} {screen.refreshRate():g} Hz: {area.width}x{area.height} capture, "
              f"1 ROI {width}x{height}, {INTERVAL * 1000:g} ms sampling, {REFRESH:g} s refresh", flush=True)
        with MSS() as grabber:
            results = []
            for mode in ("always", "on-change"):
                if args.mode in ("both", mode):
                    results.append(benchmark(window, grabber, engine, region, roi, args.trials, mode == "on-change"))
        return 0 if all(results) else 1
    finally:
        window.close()


if __name__ == "__main__":
    raise SystemExit(main())
