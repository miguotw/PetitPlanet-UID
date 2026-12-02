"""Locate a checkmark button in the lower portion of the Asia client dialog."""

import cv2
import numpy as np

from .capture.desktop import Image


def find_confirmation_button(pixels: Image) -> tuple[int, int] | None:
    """Return the button center in ROI pixels when the dialog layout matches."""
    match = locate_confirmation_button(pixels)
    return match[0] if match is not None else None


def locate_confirmation_button(pixels: Image) -> tuple[tuple[int, int], tuple[int, int, int, int]] | None:
    """Return the unique button center and bounds in ROI pixels."""
    height, width = pixels.shape[:2]
    if width < 260 or height < 70:
        return None
    gray = cv2.resize(cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY), (520, 140))
    contours, _ = cv2.findContours(cv2.inRange(gray, 0, 95), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    buttons = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (148 <= w <= 270 and 35 <= h <= 67 and y >= 6 and y + h <= 135):
            continue
        if cv2.contourArea(contour) < 0.74 * w * h:
            continue
        bands = (gray[y - 6:y - 2, x + w // 5:x + w * 4 // 5],
                 gray[y + h + 1:y + h + 5, x + w // 5:x + w * 4 // 5])
        if any((band > 175).mean() < 0.82 for band in bands):
            continue
        icon = gray[y + h // 6:y + h * 5 // 6, x + 8:x + 56]
        if _has_checkmark(icon):
            center = (round((x + w / 2) * width / 520), round((y + h / 2) * height / 140))
            bounds = (round(x * width / 520), round(y * height / 140),
                      round((x + w) * width / 520), round((y + h) * height / 140))
            buttons.append((center, bounds))
    return buttons[0] if len(buttons) == 1 else None


def dialog_signature(frame: Image, button_y: int) -> int:
    """Sample the central dialog body above the button without interpreting its text."""
    height, width = frame.shape[:2]
    bottom = max(1, button_y - height // 24)
    top = max(0, bottom - height // 7)
    body = frame[top:bottom, width * 7 // 20:width * 13 // 20]
    cells = cv2.resize(cv2.cvtColor(body, cv2.COLOR_BGR2GRAY), (64, 24), interpolation=cv2.INTER_AREA)
    return int.from_bytes(np.packbits(cells < 175).tobytes(), "big")


def _has_checkmark(icon) -> bool:
    ys, xs = np.where(icon > 200)
    if not (85 <= len(xs) <= 350 and 14 <= np.ptp(xs) <= 32 and 10 <= np.ptp(ys) <= 26):
        return False
    thirds = (xs - xs.min()) * 3 // (np.ptp(xs) + 1)
    spans = [ys[thirds == third] for third in range(3)]
    if any(not len(span) for span in spans):
        return False
    first, middle, last = map(np.median, spans)
    return middle >= first + 0.5 and middle >= last + 3
