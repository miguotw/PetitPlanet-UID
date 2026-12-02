import cv2
import numpy as np
import pytest

from petitplanet_zero.fsm import State, StateMachine
from petitplanet_zero.rules import load_rules
from petitplanet_zero.vision import Vision, parse_settings


def _frame(progress: float | None) -> np.ndarray:
    pixels = np.full((34, 408, 3), (165, 95, 40), dtype=np.uint8)
    cv2.rectangle(pixels, (17, 8), (393, 25), (26, 17, 9), -1)
    if progress is not None:
        x = round(17 + progress * 376)
        yellow = (60, 219, 253)
        cv2.line(pixels, (17, 17), (x, 17), yellow, 7)
        cv2.circle(pixels, (x, 17), 10, yellow, -1)
    return pixels


def test_progress_uses_visual_evidence_and_requires_confirmation(tmp_path):
    settings = parse_settings({"rois": {"bar": {"bounds": [0, 0, 1, 1], "ocr": False,
                                                "progress_bar": True}}}, tmp_path)
    path = tmp_path / "states.yaml"
    path.write_text("rules: [{state: PROGRESS, roi: bar, progress_bar: true}]", encoding="utf-8")
    rules = load_rules(path, settings)

    def recognize(_):
        pytest.fail("progress detection should not invoke OCR")

    vision = Vision(settings, recognize)
    fsm = StateMachine()
    fsm.start(0)
    for index, value in enumerate((0.0, 0.5, 1.0)):
        observations = vision.analyze(_frame(value), index * 0.1)
        assert observations[0].progress == pytest.approx(value, abs=0.02)
        step = fsm.observe(rules.classify(observations), index * 0.1)
        if index == 1:
            assert step.state == State.PROGRESS and not step.notify
        else:
            assert step is None

    without_marker = _frame(None)
    at_first = vision.analyze(without_marker, 1)
    assert fsm.observe(rules.classify(at_first), 1) is None
    confirmed = vision.analyze(without_marker, 1.1, force=rules.regions)
    assert fsm.observe(rules.classify(confirmed), 1.1).state == State.UNKNOWN


def test_progress_evidence_cannot_create_a_ready_rule(tmp_path):
    settings = parse_settings({"rois": {"bar": {"bounds": [0, 0, 1, 1], "progress_bar": True}}}, tmp_path)
    path = tmp_path / "states.yaml"
    path.write_text("rules: [{state: READY, roi: bar, progress_bar: true}]", encoding="utf-8")
    with pytest.raises(ValueError, match="PROGRESS state"):
        load_rules(path, settings)
