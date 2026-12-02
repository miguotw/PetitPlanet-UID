"""ROI configuration and frame-to-observation processing."""

from collections.abc import Callable
from dataclasses import dataclass, field
from math import ceil, floor
from pathlib import Path

import cv2
import numpy as np
import yaml

from .capture.desktop import Image
from .confirmation import dialog_signature, locate_confirmation_button
from .ocr import TextHit
from .progress import read_progress_bar


@dataclass(frozen=True)
class Template:
    name: str
    pixels: Image = field(repr=False)
    threshold: float = 0.95


@dataclass(frozen=True)
class Region:
    name: str
    bounds: tuple[float, float, float, float]
    ocr: bool = True
    min_confidence: float = 0.80
    change_threshold: float = 0.0
    templates: tuple[Template, ...] = ()
    progress_bar: bool = False
    confirmation_button: bool = False


@dataclass(frozen=True)
class Settings:
    regions: tuple[Region, ...]
    interval: float = 0.100
    refresh: float = 1.0


def _number(value, field_name, minimum, maximum):
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"{field_name} must be between {minimum} and {maximum}")
    return float(value)


def _mapping(value, field_name):
    if not isinstance(value, dict):
        raise ValueError(f"{field_name} must be a mapping")
    return value


def load_settings(path: Path) -> Settings:
    return parse_settings(yaml.safe_load(path.read_text(encoding="utf-8")), path.parent)


def parse_settings(raw, directory: Path) -> Settings:
    data = _mapping(raw, "configuration")
    regions = _mapping(data.get("rois"), "rois")
    if not regions:
        raise ValueError("At least one ROI is required")
    return Settings(
        tuple(parse_region(name, raw, directory) for name, raw in regions.items()),
        interval=_number(data.get("interval_ms", 100), "interval_ms", 1, 60_000) / 1000,
        refresh=_number(data.get("refresh_ms", 1000), "refresh_ms", 1, 60_000) / 1000,
    )


def parse_region(name, raw, directory: Path) -> Region:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Each ROI needs a nonempty name")
    raw = _mapping(raw, name)
    bounds = raw.get("bounds")
    if not isinstance(bounds, list) or len(bounds) != 4:
        raise ValueError(f"{name}.bounds requires x, y, width, height")
    x, y, width, height = (_number(item, f"{name}.bounds", 0, 1) for item in bounds)
    if x >= 1 or y >= 1 or not width or not height or x + width > 1 or y + height > 1:
        raise ValueError(f"{name}.bounds must fit inside the client area")
    use_ocr = raw.get("ocr", True)
    progress_bar = raw.get("progress_bar", False)
    confirmation_button = raw.get("confirmation_button", False)
    templates = _mapping(raw.get("templates", {}), f"{name}.templates")
    if not all(type(flag) is bool for flag in (use_ocr, progress_bar, confirmation_button)):
        raise ValueError(f"{name} recognition flags must be boolean")
    if not (use_ocr or templates or progress_bar or confirmation_button):
        raise ValueError(f"{name} needs a recognition strategy")
    return Region(
        name, (x, y, width, height), use_ocr,
        _number(raw.get("min_confidence", 0.80), f"{name}.min_confidence", 0, 1),
        _number(raw.get("change_threshold", 0), f"{name}.change_threshold", 0, 1),
        tuple(_load_template(key, value, directory) for key, value in templates.items()),
        progress_bar,
        confirmation_button,
    )


def _load_template(name, raw, directory: Path) -> Template:
    raw = _mapping(raw, "template")
    file_name = raw.get("path")
    if not isinstance(name, str) or not name.strip() or not isinstance(file_name, str) or not file_name:
        raise ValueError("Each template needs a name and an image path")
    # Decode bytes so Windows paths with non-ASCII names work too.
    contents = (directory / file_name).read_bytes()
    pixels = cv2.imdecode(np.frombuffer(contents, dtype=np.uint8), cv2.IMREAD_GRAYSCALE) if contents else None
    if pixels is None:
        raise ValueError(f"Could not decode template {name}")
    return Template(name, pixels, _number(raw.get("threshold", 0.95), "template threshold", 0, 1))


@dataclass(frozen=True)
class TemplateHit:
    name: str
    confidence: float
    bounds: tuple[int, int, int, int]


@dataclass(frozen=True)
class Observation:
    region: str
    reason: str
    text: tuple[TextHit, ...] = field(repr=False)
    templates: tuple[TemplateHit, ...]
    progress: float | None = None
    confirmation: tuple[int, int] | None = None
    dialog_signature: int | None = field(default=None, repr=False)
    click_bounds: tuple[int, int, int, int] | None = None


class Vision:
    def __init__(self, settings: Settings, recognize: Callable[[Image], tuple[TextHit, ...]]):
        self.settings = settings
        self.recognize = recognize
        self.previous: dict[str, tuple[float, Image]] = {}

    def reset(self) -> None:
        self.previous.clear()

    def analyze(self, frame: Image, now: float, *, force: frozenset[str] = frozenset(),
                only: frozenset[str] | None = None) -> tuple[Observation, ...]:
        results = []
        height, width = frame.shape[:2]
        for region in self.settings.regions:
            if only is not None and region.name not in only:
                continue
            x, y, w, h = region.bounds
            left, top = min(width - 1, floor(x * width)), min(height - 1, floor(y * height))
            right = max(left + 1, ceil((x + w) * width))
            bottom = max(top + 1, ceil((y + h) * height))
            pixels = frame[top:bottom, left:right]
            gray = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
            change_image = pixels if region.progress_bar else gray
            previous = self.previous.get(region.name)
            if previous is None or previous[1].shape != change_image.shape:
                reason = "initial"
            elif max(cv2.mean(cv2.absdiff(previous[1], change_image))) / 255 > region.change_threshold:
                reason = "changed"
            elif region.name in force:
                reason = "forced"
            elif now - previous[0] >= self.settings.refresh:
                reason = "refresh"
            else:
                continue
            text = tuple(
                TextHit(hit.text, hit.confidence, tuple((px + left, py + top) for px, py in hit.box))
                for hit in (self.recognize(gray) if region.ocr else ())
                if hit.confidence >= region.min_confidence
            )
            hits = []
            for template in region.templates:
                th, tw = template.pixels.shape
                if th > gray.shape[0] or tw > gray.shape[1]:
                    continue
                distances = cv2.matchTemplate(gray, template.pixels, cv2.TM_SQDIFF)
                distance, _, (tx, ty), _ = cv2.minMaxLoc(distances)
                confidence = 1 - min(1.0, max(0.0, distance) / (255**2 * tw * th))
                if confidence >= template.threshold:
                    hits.append(TemplateHit(template.name, confidence, (left + tx, top + ty, tw, th)))
            progress = read_progress_bar(pixels) if region.progress_bar else None
            button = locate_confirmation_button(pixels) if region.confirmation_button else None
            confirmation = signature = bounds = None
            if button is not None:
                (x, y), (x1, y1, x2, y2) = button
                confirmation = (left + x, top + y)
                signature = dialog_signature(frame, confirmation[1])
                bounds = (left + x1, top + y1, left + x2, top + y2)
            self.previous[region.name] = (now, change_image.copy() if region.progress_bar else gray)
            results.append(Observation(region.name, reason, text, tuple(hits), progress, confirmation, signature,
                                       bounds))
        return tuple(results)
