"""Long-lived RapidOCR engine configured for local Traditional Chinese recognition."""

from dataclasses import dataclass, field

import numpy as np
from numpy.typing import NDArray
from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR


@dataclass(frozen=True)
class TextHit:
    text: str = field(repr=False)
    confidence: float
    box: tuple[tuple[float, float], ...]


def create_engine(*, threads: int = 2, box_threshold: float = 0.70) -> RapidOCR:
    return RapidOCR(params={
        "Global.use_cls": False,
        "Global.log_level": "error",
        "Global.text_score": 0.5,
        "Det.limit_type": "max",
        "Det.limit_side_len": 640,
        "Det.box_thresh": box_threshold,
        "Det.ocr_version": OCRVersion.PPOCRV6,
        "Det.model_type": ModelType.SMALL,
        "Rec.lang_type": LangRec.CHINESE_CHT,
        "Rec.ocr_version": OCRVersion.PPOCRV6,
        "Rec.model_type": ModelType.SMALL,
        "EngineConfig.onnxruntime.use_cuda": False,
        "EngineConfig.onnxruntime.intra_op_num_threads": threads,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    })


class TraditionalChineseOCR:
    def __init__(self):
        self.engine = create_engine()

    def __call__(self, pixels: NDArray[np.uint8]) -> tuple[TextHit, ...]:
        result = self.engine(pixels)
        if result.txts is None or result.scores is None or result.boxes is None:
            return ()
        return tuple(
            TextHit(text, float(score), tuple((float(x), float(y)) for x, y in box))
            for text, score, box in zip(result.txts, result.scores, result.boxes, strict=True)
        )
