"""Capture the current client area through a replaceable desktop backend."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Protocol

import cv2
import numpy as np
from mss import MSS, ScreenShotError
from numpy.typing import NDArray

from .win32 import (
    ClientArea, ProcessIdentity, executable_key, find_window_owners, find_windows,
    get_client_area, matches_window, process_identity,
)


Image = NDArray[np.uint8]


class FrameUnavailable(Exception):
    """The current client area cannot supply a usable frame."""


class DesktopBackend(Protocol):
    def grab(self, area: ClientArea) -> Image: ...


class MSSBackend:
    def __init__(self, session: MSS):
        self.session = session

    def grab(self, area: ClientArea) -> Image:
        region = {"left": area.left, "top": area.top, "width": area.width, "height": area.height}
        try:
            if not _covered(region, self.session.monitors[1:]):
                raise FrameUnavailable("client_area_off_screen")
            pixels = np.asarray(self.session.grab(region))
        except (ScreenShotError, OSError) as error:
            raise FrameUnavailable("capture_failed") from error
        if pixels.shape != (area.height, area.width, 4) or pixels.dtype != np.uint8:
            raise FrameUnavailable("invalid_frame")
        return cv2.cvtColor(pixels, cv2.COLOR_BGRA2BGR)


def _covered(region: Mapping[str, int], displays: list[Mapping[str, int]]) -> bool:
    """Check coverage by physical monitors, including gaps in the virtual desktop."""
    left, top = region["left"], region["top"]
    right, bottom = left + region["width"], top + region["height"]
    remaining = [(left, top, right, bottom)]
    for display in displays:
        dl, dt = display["left"], display["top"]
        dr, db = dl + display["width"], dt + display["height"]
        uncovered = []
        for l, t, r, b in remaining:
            x1, y1, x2, y2 = max(l, dl), max(t, dt), min(r, dr), min(b, db)
            if x1 >= x2 or y1 >= y2:
                uncovered.append((l, t, r, b))
                continue
            for piece in ((l, t, r, y1), (l, y2, r, b), (l, y1, x1, y2), (x2, y1, r, y2)):
                if piece[0] < piece[2] and piece[1] < piece[3]:
                    uncovered.append(piece)
        remaining = uncovered
        if not remaining:
            return True
    return False


@dataclass(frozen=True)
class CapturedFrame:
    pixels: Image = field(repr=False)
    target: tuple[int, ClientArea]
    owner: tuple[int, ProcessIdentity] | None = field(default=None, repr=False)


@dataclass
class WindowCapture:
    title: str
    process_id: int | None
    backend: DesktopBackend
    locate: Callable[[str, int], list[int]] = find_windows
    measure: Callable[[int], ClientArea | None] = get_client_area
    matches: Callable[[int, str, int], bool] = matches_window
    hwnd: int | None = field(default=None, init=False)
    executable: str | None = field(default=None, kw_only=True)
    locate_owners: Callable[[str], list[tuple[int, int]]] = field(default=find_window_owners, kw_only=True)
    identify: Callable[[int], ProcessIdentity | None] = field(default=process_identity, kw_only=True)
    _image: str | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        if (self.executable is None) == (self.process_id is None):
            raise ValueError("Select a process ID or an executable path")
        if self.executable is not None:
            self._image = executable_key(self.executable)

    def read(self) -> CapturedFrame:
        try:
            return self._read()
        except OSError as error:
            self.hwnd = None
            raise FrameUnavailable("capture_failed") from error

    def _read(self) -> CapturedFrame:
        if self._image is None:
            pid = self.process_id
            assert pid is not None
            hwnd = self._find_by_pid(pid)
            owner = None
        else:
            hwnd, pid, identity = self.locate_executable_window()
            owner = (pid, identity)
        area = self.measure(hwnd)
        if area is None:
            self.hwnd = None
            raise FrameUnavailable("target_unavailable")
        pixels = self.backend.grab(area)
        if (not self.matches(hwnd, self.title, pid) or self.measure(hwnd) != area
                or (owner is not None and self.identify(pid) != owner[1])):
            self.hwnd = None
            raise FrameUnavailable("target_changed_during_capture")
        if pixels.shape != (area.height, area.width, 3) or pixels.dtype != np.uint8 or not pixels.any():
            raise FrameUnavailable("invalid_frame")
        return CapturedFrame(pixels, (hwnd, area), owner)

    def _find_by_pid(self, pid: int) -> int:
        if self.hwnd is not None and self.matches(self.hwnd, self.title, pid):
            return self.hwnd
        self.hwnd = None
        candidates = self.locate(self.title, pid)
        if len(candidates) != 1:
            raise FrameUnavailable("target_missing" if not candidates else "target_ambiguous")
        self.hwnd = candidates[0]
        return self.hwnd

    def locate_executable_window(self) -> tuple[int, int, ProcessIdentity]:
        """Identify one executable-owned window before reading its client area."""
        if self._image is None:
            raise FrameUnavailable("target_identity_unavailable")
        identities: dict[int, ProcessIdentity | None] = {}
        candidates = []
        for hwnd, pid in self.locate_owners(self.title):
            if pid not in identities:
                identities[pid] = self.identify(pid)
            identity = identities[pid]
            if identity is not None and identity.image == self._image:
                candidates.append((hwnd, pid, identity))
        if len(candidates) > 1:
            raise FrameUnavailable("target_ambiguous")
        if None in identities.values():
            raise FrameUnavailable("target_identity_unavailable")
        if not candidates:
            raise FrameUnavailable("target_missing")
        return candidates[0]
