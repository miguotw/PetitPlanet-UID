from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

from petitplanet_zero.roi_config import RoiDocument
from petitplanet_zero.vision import load_settings


def test_save_as_rebases_templates_and_retains_unedited_settings(tmp_path: Path):
    original, output = tmp_path / "original", tmp_path / "output"
    original.mkdir()
    output.mkdir()
    ok, image = cv2.imencode(".png", np.array([[15, 180]], dtype=np.uint8))
    assert ok
    (original / "sample.png").write_bytes(image.tobytes())
    source = original / "roi.yaml"
    source.write_text("""
interval_ms: 150
rois:
  old:
    bounds: [0, 0, 1, 1]
    ocr: false
    change_threshold: 0.2
    templates:
      indicator: {path: sample.png, threshold: 0.92}
""", encoding="utf-8")
    states = original / "states.yaml"
    states.write_text("rules: [{state: CLOSED, roi: old, template: indicator}]", encoding="utf-8")
    document = RoiDocument(source)
    destination = output / "roi.yaml"
    document.update("old", "renamed", (0.1, 0.2, 0.4, 0.2), 0.9)
    destination.write_text("untouched", encoding="utf-8")
    with pytest.raises(ValueError, match="configured ROI"):
        document.save(destination, states)
    assert destination.read_text(encoding="utf-8") == "untouched"
    document.update("renamed", "old", (0.1, 0.2, 0.4, 0.2), 0.9)
    document.update(None, "secondary", (0, 0, 0.2, 0.1), 0.85)
    document.save(destination, states)
    settings = load_settings(destination)
    first, second = settings.regions
    assert settings.interval == 0.15 and second.name == "secondary"
    assert first.name == "old" and first.bounds == (0.1, 0.2, 0.4, 0.2)
    assert first.min_confidence == 0.9 and first.change_threshold == 0.2 and not first.ocr
    assert first.templates[0].pixels.tolist() == [[15, 180]]
    assert first.templates[0].threshold == 0.92
    assert yaml.safe_load(source.read_text(encoding="utf-8"))["rois"]["old"]["bounds"] == [0, 0, 1, 1]
