"""Open a local test window with selectable synthetic game screens."""

import argparse
import os

from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication, QComboBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from petitplanet_zero.simulation import PROMPTS, render_frame


TITLE = "PetitPlanet-Zero Mock Client"


def create_window(initial: str) -> QWidget:
    window = QWidget()
    window.setWindowTitle(TITLE)
    canvas = QLabel()
    screens = QComboBox()
    for name, text in PROMPTS.items():
        screens.addItem(f"{name} · {text}" if text else name, name)
    screens.setCurrentIndex(screens.findData(initial))

    def draw_screen():
        frame = render_frame(screens.currentData())
        image = QImage(frame.tobytes(), frame.width, frame.height, frame.width * 3, QImage.Format.Format_RGB888)
        canvas.setPixmap(QPixmap.fromImage(image.copy()))

    screens.currentIndexChanged.connect(draw_screen)
    controls = QHBoxLayout()
    controls.addWidget(screens)
    controls.addWidget(QLabel(f"PID {os.getpid()}"))
    layout = QVBoxLayout(window)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(canvas)
    layout.addLayout(controls)
    draw_screen()
    window.adjustSize()
    window.setFixedSize(window.size())
    return window


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screen", choices=PROMPTS, default="closed")
    args = parser.parse_args()

    app = QApplication([])
    window = create_window(args.screen)
    window.show()
    print(f"Window: {TITLE} | PID: {os.getpid()}", flush=True)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
