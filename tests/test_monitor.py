from collections import deque

import cv2
import numpy as np
import pytest

from petitplanet_zero.capture.desktop import FrameUnavailable, MSSBackend, WindowCapture
from petitplanet_zero.capture.win32 import ClientArea, ProcessIdentity, executable_key
from petitplanet_zero.main import Monitor
from petitplanet_zero.ocr import TextHit
from petitplanet_zero.vision import Region, Settings, Vision, load_settings


def test_roi_options_and_new_observations(tmp_path):
    template = np.array([[0, 255], [255, 0]], dtype=np.uint8)
    _, encoded = cv2.imencode(".png", template)
    (tmp_path / "範本.png").write_bytes(encoded.tobytes())
    config = tmp_path / "roi.yaml"
    config.write_text("""
rois:
  status:
    bounds: [0.25, 0.25, 0.5, 0.5]
    templates:
      indicator: {path: 範本.png, threshold: 0.999}
""", encoding="utf-8")
    frame = np.full((16, 20, 3), 100, dtype=np.uint8)
    frame[6:8, 7:9] = template[:, :, None]
    seen = []

    def recognize(pixels):
        seen.append(pixels.shape)
        return (TextHit("維護中", 0.90, ((2, 3),)), TextHit("開放", 0.60, ((3, 4),)))

    vision = Vision(load_settings(config), recognize)
    result, = vision.analyze(frame, 0.0)
    assert seen == [(8, 10)]
    assert result.reason == "initial"
    assert result.text == (TextHit("維護中", 0.90, ((7, 7),)),)
    assert result.templates[0].bounds == (7, 6, 2, 2)
    assert vision.analyze(frame, 0.1) == ()
    assert vision.analyze(frame, 0.2, force=frozenset({"status"}))[0].reason == "forced"
    assert vision.analyze(frame, 1.3)[0].reason == "refresh"
    frame[5, 6] = 255
    assert vision.analyze(frame, 1.4)[0].reason == "changed"


@pytest.mark.parametrize("bounds", ["[0.8, 0, 0.3, 1]", "[0, 0, 0, 1]", "[true, 0, 0.2, 1]"])
def test_invalid_roi_is_rejected(tmp_path, bounds):
    config = tmp_path / "roi.yaml"
    config.write_text(f"rois: {{status: {{bounds: {bounds}}}}}", encoding="utf-8")
    with pytest.raises(ValueError, match="bounds"):
        load_settings(config)


def test_monitor_pauses_and_reanalyzes_after_loss_or_geometry_change():
    area = ClientArea(-100, 100, 20, 10, 120)
    moved = ClientArea(0, 100, 20, 10, 120)
    active_area = [area]
    candidates = [12]
    pixels = np.ones((10, 20, 3), dtype=np.uint8)
    frames = deque([pixels, pixels, pixels, np.zeros_like(pixels), pixels, pixels])

    class Backend:
        def grab(self, _area):
            return frames.popleft()

    capture = WindowCapture("Mock", 1234, Backend(), lambda *_: candidates,
                            lambda _: active_area[0], lambda handle, *_: handle in candidates)
    vision = Vision(Settings((Region("status", (0, 0, 1, 1)),)), lambda _: ())
    monitor = Monitor(capture.read, vision, clock=lambda: 0.0)
    assert monitor.sample().observations[0].reason == "initial"
    assert monitor.sample().observations == ()
    active_area[0] = moved
    assert monitor.sample().observations[0].reason == "initial"
    assert monitor.sample().issue == "invalid_frame"
    assert monitor.sample().observations[0].reason == "initial"
    active_area[0] = None
    assert monitor.sample().issue == "target_unavailable"
    candidates.clear()
    assert monitor.sample().issue == "target_missing"
    candidates[:] = [13, 14]
    assert monitor.sample().issue == "target_ambiguous"
    candidates.pop()
    active_area[0] = area
    assert monitor.sample().observations[0].reason == "initial"


def test_capture_discards_frame_if_target_moves_during_grab():
    areas = iter((ClientArea(0, 0, 20, 10, 120), ClientArea(20, 0, 20, 10, 120)))

    class Backend:
        def grab(self, _area):
            return np.ones((10, 20, 3), dtype=np.uint8)

    capture = WindowCapture("Mock", 1234, Backend(), lambda *_: [12],
                            lambda _: next(areas), lambda *_: True)
    with pytest.raises(FrameUnavailable, match="target_changed_during_capture"):
        capture.read()


def test_executable_capture_waits_and_reconnects_only_to_a_unique_matching_window():
    image = executable_key(r"C:\Games\PetitPlanet.exe")
    owners = [(10, 100)]
    identities = {
        100: ProcessIdentity(executable_key(r"C:\Other\PetitPlanet.exe"), 1),
        200: ProcessIdentity(image, 2),
        300: ProcessIdentity(image, 3),
        400: None,
    }
    area = ClientArea(0, 0, 20, 10, 120)
    grabs = []

    class Backend:
        def grab(self, area):
            grabs.append(area)
            return np.ones((10, 20, 3), dtype=np.uint8)

    capture = WindowCapture(
        "Mock", None, Backend(), measure=lambda _: area,
        matches=lambda hwnd, _, pid: (hwnd, pid) in owners,
        executable=r"c:/GAMES/PETITPLANET.EXE", locate_owners=lambda _: owners, identify=identities.get,
    )
    vision = Vision(Settings((Region("status", (0, 0, 1, 1)),)), lambda _: ())
    monitor = Monitor(capture.read, vision, clock=lambda: 0.0)
    assert monitor.sample().issue == "target_missing"
    assert not grabs

    owners.append((20, 200))
    assert monitor.sample().observations[0].reason == "initial"
    assert monitor.target == (20, area)
    owners.append((21, 200))
    assert monitor.sample().issue == "target_ambiguous"
    owners[-1] = (30, 300)
    assert monitor.sample().issue == "target_ambiguous"
    owners[-1] = (40, 400)
    assert monitor.sample().issue == "target_identity_unavailable"
    assert len(grabs) == 1

    owners[:] = [(10, 100)]
    assert monitor.sample().issue == "target_missing"
    owners.append((30, 300))
    assert monitor.sample().observations[0].reason == "initial"
    assert monitor.target == (30, area)

    # A window can be rebuilt inside the same process, or a PID/handle can be reused.
    owners[-1] = (31, 300)
    assert monitor.sample().target_changed
    assert monitor.target == (31, area)
    identities[300] = ProcessIdentity(image, 4)
    assert monitor.sample().target_changed


def test_executable_capture_discards_frame_when_process_changes_during_grab():
    image = executable_key(r"C:\Games\PetitPlanet.exe")
    identity = ProcessIdentity(image, 1)
    area = ClientArea(0, 0, 20, 10, 120)

    class Backend:
        def grab(self, _):
            nonlocal identity
            identity = ProcessIdentity(image, 2)
            return np.ones((10, 20, 3), dtype=np.uint8)

    capture = WindowCapture(
        "Mock", None, Backend(), measure=lambda _: area, matches=lambda *_: True,
        executable=image, locate_owners=lambda _: [(10, 100)], identify=lambda _: identity,
    )
    with pytest.raises(FrameUnavailable, match="target_changed_during_capture"):
        capture.read()


def test_mss_backend_accepts_negative_coordinates_and_rejects_monitor_gaps():
    class Session:
        monitors = [{}, {"left": -30, "top": 0, "width": 30, "height": 30},
                    {"left": 0, "top": 10, "width": 30, "height": 30}]

        def grab(self, region):
            assert region["left"] == -10
            return np.full((region["height"], region["width"], 4), (10, 20, 30, 255), dtype=np.uint8)

    backend = MSSBackend(Session())
    assert backend.grab(ClientArea(-10, 10, 20, 10, 120))[0, 0].tolist() == [10, 20, 30]
    with pytest.raises(FrameUnavailable, match="client_area_off_screen"):
        backend.grab(ClientArea(-10, 0, 20, 10, 120))
