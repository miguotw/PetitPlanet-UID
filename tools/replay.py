"""Replay synthetic scenarios or local client samples at a fixed sampling interval."""

import argparse
import json
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack
from pathlib import Path

import cv2
import numpy as np
import yaml
from yaml import YAMLError

from petitplanet_zero.capture.desktop import CapturedFrame, FrameUnavailable, Image
from petitplanet_zero.capture.win32 import ClientArea
from petitplanet_zero.fsm import State, Transition
from petitplanet_zero.main import Monitor, Sample, StateTracking
from petitplanet_zero.ocr import TraditionalChineseOCR
from petitplanet_zero.rules import RuleBook, load_rules
from petitplanet_zero.vision import Settings, Vision, load_settings


ROOT = Path(__file__).resolve().parents[1]
SCENARIOS = {
    "opening": (
        ("closed", "button", "update_confirmation", "update_progress", "button", "ready", None, "ready"),
        (State.SEARCHING, State.CLOSED, State.UNKNOWN, State.READY, State.PAUSED, State.READY, State.STOPPED),
    ),
    "server": (
        ("maintenance", "connecting", "timeout", "rate_limit", "queue", "character", "in_game"),
        (State.SEARCHING, State.MAINTENANCE, State.CONNECTING, State.TIMEOUT, State.RATE_LIMIT,
         State.QUEUE, State.CHARACTER_CREATION, State.IN_GAME, State.STOPPED),
    ),
    "authentication": (
        ("login_required", "session_expired", "login_success", "login_failure", "captcha", "mfa"),
        (State.SEARCHING, State.AUTH_REQUIRED, State.SESSION_EXPIRED, State.UNKNOWN,
         State.CAPTCHA_REQUIRED, State.MFA_REQUIRED, State.STOPPED),
    ),
}


def _scenario_frames(names: Iterable[str | None]) -> Iterator[Image | None]:
    from petitplanet_zero.simulation import render_frame

    for name in names:
        pixels = None if name is None else cv2.cvtColor(np.asarray(render_frame(name)), cv2.COLOR_RGB2BGR)
        for _ in range(2):
            yield pixels


def _manifest_frames(path: Path) -> Iterator[Image | None]:
    items = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(items, list) or not items:
        raise ValueError("Expected a nonempty list of frames")
    for item in items:
        if not isinstance(item, dict) or set(item) - {"image", "repeat", "unavailable"}:
            raise ValueError("Expected an image or unavailable frame")
        repeats = item.get("repeat", 1)
        if type(repeats) is not int or not 1 <= repeats <= 10000:
            raise ValueError("repeat must be between 1 and 10000")
        if item.get("unavailable") is True and "image" not in item:
            pixels = None
        elif "unavailable" not in item and isinstance(item.get("image"), str) and item["image"].strip():
            raw = (path.parent / item["image"]).read_bytes()
            pixels = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR) if raw else None
            if pixels is None:
                raise ValueError("Could not decode replay image")
        else:
            raise ValueError("Each entry needs an image or unavailable: true")
        for _ in range(repeats):
            yield pixels


def replay(frames: Iterable[Image | None], settings: Settings, rules: RuleBook, recognize,
           *, inspect: Callable[[int, Sample], None] | None = None) -> Iterator[Transition]:
    now = 0.0
    pixels = None

    def capture() -> CapturedFrame:
        if pixels is None:
            raise FrameUnavailable("replay_unavailable")
        height, width = pixels.shape[:2]
        return CapturedFrame(pixels, (1, ClientArea(0, 0, width, height, 96)))

    monitor = Monitor(capture, Vision(settings, recognize), clock=lambda: now)
    tracking = StateTracking(rules)
    started = tracking.fsm.start(now)
    if started:
        yield started
    for index, pixels in enumerate(frames):
        now = index * settings.interval
        sample = tracking.sample(monitor, now, fresh=inspect is not None)
        if inspect is not None:
            inspect(index, sample)
        event = tracking.observe(sample, now)
        if event:
            yield event
    stopped = tracking.fsm.stop(now)
    if stopped:
        yield stopped


def _report(events: Iterable[Transition]) -> Iterator[Transition]:
    for event in events:
        print(f"state from={event.previous} to={event.state} reason={event.reason}")
        if event.notify:
            print(f"notification state={event.state}")
        yield event


def _acceptance_frames(samples: Path, steps: list, area: tuple[int, int, int, int], stack: ExitStack):
    videos = {}
    x, y, width, height = area
    for step in steps:
        name = step.get("image", step.get("video", ""))
        path = samples / name
        if not name or Path(name).name != name or not path.is_file():
            raise ValueError(f"Local replay sample is missing or invalid: {name}")
        if "video" in step:
            if path not in videos:
                video = cv2.VideoCapture(str(path))
                stack.callback(video.release)
                if not video.isOpened():
                    raise ValueError(f"Could not open local video: {name}")
                videos[path] = video
            video = videos[path]
            index = step["frame"]
            if type(index) is not int or not 0 <= index < int(video.get(cv2.CAP_PROP_FRAME_COUNT)):
                raise ValueError(f"Video frame is outside the file: {name} frame {index}")
            if not video.set(cv2.CAP_PROP_POS_FRAMES, index):
                raise ValueError(f"Could not seek to video frame: {name} frame {index}")
            ok, image = video.read()
            if not ok or int(video.get(cv2.CAP_PROP_POS_FRAMES)) != index + 1:
                raise ValueError(f"Could not read video frame: {name} frame {index}")
        else:
            raw = path.read_bytes()
            image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR) if raw else None
        if image is None or x + width > image.shape[1] or y + height > image.shape[0]:
            raise ValueError(f"Client area is outside the sample: {name}")
        image = image[y:y + height, x:x + width].copy()
        for left, top, right, bottom in step.get("redact", []):
            if not (0 <= left < right <= width and 0 <= top < bottom <= height):
                raise ValueError(f"Invalid redaction rectangle: {name}")
            image[top:bottom, left:right] = 0
        yield from (image for _ in range(step.get("repeat", 3)))


def _run_acceptance(path: Path, samples: Path, settings: Settings, rules: RuleBook, recognize) -> bool:
    suite = yaml.safe_load(path.read_text(encoding="utf-8"))
    x, y, width, height = area = tuple(suite["client_area"])
    if not all(type(value) is int for value in area) or min(x, y) < 0 or min(width, height) <= 0:
        raise ValueError("client_area must be [left, top, width, height] in pixels")
    tolerance = suite.get("button_tolerance_px", 0)
    if type(tolerance) is not int or tolerance < 0:
        raise ValueError("button_tolerance_px must be a non-negative integer")
    cases = suite["cases"]
    if not isinstance(cases, dict) or not cases:
        raise ValueError("The acceptance suite needs at least one case")
    ok = True
    for name, case in cases.items():
        steps = case["frames"]
        if not isinstance(steps, list) or not steps:
            raise ValueError(f"Case {name} needs at least one frame")
        checks = {}
        index = 0
        for step in steps:
            if not isinstance(step, dict) or ("video" in step) == ("image" in step):
                raise ValueError("Each frame needs an image or a video")
            repeats = step.get("repeat", 3)
            if type(repeats) is not int or not 1 <= repeats <= 10000:
                raise ValueError("repeat must be between 1 and 10000")
            if "button" in step:
                checks[index] = step["button"]
            index += repeats
        mismatches = []

        def inspect(index: int, sample: Sample) -> None:
            if index not in checks:
                return
            points = [item.confirmation for item in sample.observations if item.confirmation is not None]
            expected = checks[index]
            matched = not points if expected is None else (
                len(points) == 1 and all(abs(actual - target) <= tolerance
                                         for actual, target in zip(points[0], expected, strict=True))
            )
            if not matched:
                mismatches.append(f"sample {index}: button expected {expected}, got {points}")

        with ExitStack() as stack:
            frames = _acceptance_frames(samples, steps, area, stack)
            events = tuple(replay(frames, settings, rules, recognize, inspect=inspect))
        states = [event.state.value for event in events]
        notices = sum(event.state == State.READY and event.notify for event in events)
        if states != case["states"]:
            mismatches.append(f"states expected {case['states']}, got {states}")
        if notices != case["ready_notifications"]:
            mismatches.append(f"READY notification count expected {case['ready_notifications']}, got {notices}")
        print(f"{'FAIL' if mismatches else 'PASS'} acceptance={name} states={' -> '.join(states)} READY={notices}")
        for mismatch in mismatches:
            print(f"  {mismatch}")
        ok = ok and not mismatches
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--scenario", choices=SCENARIOS)
    source.add_argument("--manifest", type=Path, help="JSON list of image paths and repeat counts")
    source.add_argument("--acceptance", type=Path, nargs="?", const=ROOT / "config/replay.asia.prelaunch.yaml",
                        help="verify a fixed local sample suite (defaults to the Asia pre-launch suite)")
    parser.add_argument("--samples-dir", type=Path, default=ROOT / ".temp/client-samples")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--states", type=Path)
    args = parser.parse_args()

    try:
        profile = "asia.prelaunch" if args.acceptance else "example"
        settings = load_settings(args.config or ROOT / f"config/roi.{profile}.yaml")
        rules = load_rules(args.states or ROOT / f"config/states.{profile}.yaml", settings)
        recognize = TraditionalChineseOCR() if any(region.ocr for region in settings.regions) else lambda _: ()
        if args.acceptance:
            return 0 if _run_acceptance(args.acceptance, args.samples_dir, settings, rules, recognize) else 1
        if args.manifest:
            for _ in _report(replay(_manifest_frames(args.manifest), settings, rules, recognize)):
                pass
            return 0

        for name in (args.scenario,) if args.scenario else SCENARIOS:
            frames, expected = SCENARIOS[name]
            print(f"scenario={name}")
            events = tuple(_report(replay(_scenario_frames(frames), settings, rules, recognize)))
            states = tuple(event.state for event in events)
            ready_notices = sum(event.state == State.READY and event.notify for event in events)
            expected_ready_notices = int(State.READY in expected)
            if states != expected or ready_notices != expected_ready_notices:
                print(f"FAIL scenario={name}")
                return 1
            print(f"PASS scenario={name}")
    except (OSError, TypeError, KeyError, ValueError, YAMLError, cv2.error) as error:
        if args.acceptance:
            print(f"Acceptance could not run: {error}")
            return 2
        print("Replay failed. Check the ROI settings, state rules, image sequence and local fonts.")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
