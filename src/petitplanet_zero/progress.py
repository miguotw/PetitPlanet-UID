"""Recognize the Asia client's horizontal progress bar from its pixels."""

import cv2
import numpy as np

from .capture.desktop import Image


def read_progress_bar(pixels: Image) -> float | None:
    """Estimate fill from the yellow marker, or return None without bar evidence."""
    # Coordinates are measured within the reference ROI, not the full window.
    if pixels.shape[0] < 12 or pixels.shape[1] < 120:
        return None
    reference = cv2.resize(pixels, (408, 34), interpolation=cv2.INTER_LINEAR)
    hsv = cv2.cvtColor(reference, cv2.COLOR_BGR2HSV)
    dark = hsv[:, :, 2] < 115
    # The dark track spans most of the ROI above and below the yellow fill.
    if max(dark[8:12, 23:378].mean(axis=1).max(), dark[23:26, 23:378].mean(axis=1).max()) < 0.83:
        return None
    yellow = cv2.inRange(hsv, (15, 75, 200), (43, 255, 255)) != 0
    # The marker protrudes on both sides of the thin fill, including at 0%.
    marker = (yellow[7:12].sum(axis=0) >= 3) & (yellow[24:28].sum(axis=0) >= 2) & yellow[17]
    edges = np.flatnonzero(np.diff(marker.astype(np.int8), prepend=0, append=0))
    candidates = []
    for left, right in zip(edges[::2], edges[1::2]):
        center = float(left + right - 1) / 2
        if not (8 <= right - left <= 30 and 12 <= center <= 400):
            continue
        if center >= 30 and yellow[16:19, 20:int(center) - 5].mean() < 0.80:
            continue
        candidates.append(center)
    if len(candidates) != 1:
        return None
    return min(1.0, max(0.0, (candidates[0] - 17) / (393 - 17)))
