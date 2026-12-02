"""Run the Phase 1 desktop capture and recognition pipeline."""

import argparse
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event
from time import monotonic, perf_counter

from mss import MSS
from yaml import YAMLError

from .capture.desktop import CapturedFrame, FrameUnavailable, MSSBackend, WindowCapture
from .capture.win32 import ClientArea, ProcessIdentity, executable_key
from .fsm import StateMachine, Transition
from .input.hotkey import GlobalStopHotkey
from .ocr import TraditionalChineseOCR
from .rules import RuleBook, load_rules
from .vision import Observation, Vision, load_settings


_SAMPLE_LOG = logging.getLogger("petitplanet_zero.samples")


@dataclass(frozen=True)
class Sample:
    issue: str | None
    observations: tuple[Observation, ...] = field(default=(), repr=False)
    target_changed: bool = False
    capture_ms: float = 0.0
    recognition_ms: float | None = None


class Monitor:
    def __init__(self, capture: Callable[[], CapturedFrame], vision: Vision,
                 clock: Callable[[], float] = monotonic):
        self.capture = capture
        self.vision = vision
        self.clock = clock
        self.target: tuple[int, ClientArea] | None = None
        self.owner: tuple[int, ProcessIdentity] | None = None

    def sample(self, *, force: frozenset[str] = frozenset(),
               group: frozenset[str] = frozenset()) -> Sample:
        started = perf_counter()
        try:
            frame = self.capture()
        except FrameUnavailable as error:
            self.vision.reset()
            self.target = None
            self.owner = None
            return Sample(str(error))
        captured = perf_counter()
        changed = frame.target != self.target or frame.owner != self.owner
        if changed:
            self.vision.reset()
            self.target = frame.target
            self.owner = frame.owner
        now = self.clock()
        observations = self.vision.analyze(frame.pixels, now, force=force)
        evaluated = group.intersection(item.region for item in observations)
        if evaluated and evaluated != group:
            missing = group - evaluated
            observations += self.vision.analyze(frame.pixels, now, force=missing, only=missing)
        return Sample(None, observations, changed, (captured - started) * 1000,
                      (perf_counter() - captured) * 1000 if observations else None)


class StateTracking:
    """Evaluate complete frame observations through the normal monitoring FSM."""

    def __init__(self, rules: RuleBook):
        self.rules = rules
        self.fsm = StateMachine(rules.confirmations, rules.timeout)

    def sample(self, monitor: Monitor, now: float, *, fresh: bool = False) -> Sample:
        regions = self.rules.regions
        force = regions if fresh or self.fsm.needs_fresh_frame(now) else frozenset()
        return monitor.sample(force=force, group=regions)

    def observe(self, sample: Sample, now: float) -> Transition | None:
        if sample.issue:
            return self.fsm.unavailable(now)
        if sample.target_changed:
            self.fsm.target_changed(now)
        return self.fsm.observe(self.rules.classify(sample.observations), now)


def _positive_integer(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title", required=True, help="exact Win32 window title")
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--pid", type=_positive_integer, help="window owner process ID")
    target.add_argument("--exe", help="full executable path for automatic window reconnection")
    parser.add_argument("--config", required=True, type=Path, help="ROI YAML file")
    parser.add_argument("--states", type=Path, help="state rule YAML file")
    parser.add_argument("--samples", type=_positive_integer, help="stop after this many capture attempts")
    parser.add_argument("--verbose", action="store_true", help="log sampling time and observation counts")
    args = parser.parse_args()
    if not args.title.strip():
        parser.error("--title must be nonempty")
    if args.exe is not None:
        try:
            executable_key(args.exe)
        except ValueError as error:
            parser.error(str(error))

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _SAMPLE_LOG.setLevel(logging.DEBUG if args.verbose else logging.INFO)
    try:
        settings = load_settings(args.config)
        rules = load_rules(args.states, settings) if args.states else None
    except (OSError, UnicodeError, ValueError, YAMLError):
        logging.error("Could not load ROI or state configuration; check the YAML and ROI references")
        return 2
    try:
        recognize = TraditionalChineseOCR() if any(region.ocr for region in settings.regions) else lambda _: ()
        stopped = Event()
        with GlobalStopHotkey(stopped), MSS() as session:
            capture = WindowCapture(args.title, args.pid, MSSBackend(session), executable=args.exe)
            monitor = Monitor(capture.read, Vision(settings, recognize))
            return _run(monitor, settings.interval, args.samples, rules, stopped)
    except KeyboardInterrupt:
        logging.info("Stopped")
        return 0
    except Exception:
        # Exceptions from capture and inference can include data from the frame.
        logging.error("Monitoring stopped after a capture or recognition error")
        return 1


def _emit(event: Transition | None) -> None:
    if event is None:
        return
    logging.info("state from=%s to=%s reason=%s", event.previous, event.state, event.reason)
    if event.notify:
        logging.info("notification state=%s", event.state)


def _run(monitor: Monitor, interval: float, limit: int | None, rules: RuleBook | None = None,
         stopped: Event | None = None) -> int:
    if stopped is None:
        stopped = Event()
    tracking = StateTracking(rules) if rules else None
    fsm = tracking.fsm if tracking else None
    if fsm:
        _emit(fsm.start(monotonic()))
    try:
        _sample_loop(monitor, interval, limit, tracking, stopped)
    except KeyboardInterrupt:
        stopped.set()
    except Exception:
        if fsm:
            _emit(fsm.fail(monotonic()))
        raise
    if fsm:
        _emit(fsm.stop(monotonic()))
    elif stopped.is_set():
        logging.info("Stopped")
    return 0


def _sample_loop(monitor: Monitor, interval: float, limit: int | None,
                 tracking: StateTracking | None, stopped: Event) -> None:
    previous_issue = "starting"
    deadline = monotonic()
    attempts = 0
    while limit is None or attempts < limit:
        if stopped.wait(max(0.0, deadline - monotonic())):
            break
        started = monotonic()
        sample = tracking.sample(monitor, started) if tracking else monitor.sample()
        if stopped.is_set():
            break
        attempts += 1
        _SAMPLE_LOG.debug("sample elapsed_ms=%.3f observations=%d", (monotonic() - started) * 1000,
                          len(sample.observations))
        if sample.issue != previous_issue:
            if sample.issue is None:
                logging.info("Target available")
            else:
                logging.warning("Capture paused: %s", sample.issue)
        previous_issue = sample.issue
        if tracking:
            _emit(tracking.observe(sample, monotonic()))
        elif sample.observations:
            logging.info("Analyzed %d ROI(s)", len(sample.observations))
        deadline += interval
        now = monotonic()
        if deadline < now:
            deadline += (int((now - deadline) / interval) + 1) * interval


if __name__ == "__main__":
    raise SystemExit(main())
