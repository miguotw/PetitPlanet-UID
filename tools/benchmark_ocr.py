"""Measure local RapidOCR on synthetic horizontal Traditional Chinese ROIs."""

import argparse
import os
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter

import numpy as np
from PIL import Image, ImageDraw, ImageFont
from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR


PHRASES = (
    "伺服器維護中", "請稍後再試", "連線逾時", "登入驗證失敗",
    "工作階段已失效", "佇列等待中", "角色建立完成", "遊戲尚未開放",
)
PROFILES = (
    ("normal", 384, 96, "msjh.ttc", 28, 246, 24),
    ("dark", 320, 80, "mingliu.ttc", 22, 28, 225),
    ("small_dim", 240, 64, "msjh.ttc", 16, 42, 119),
)
HOLDOUT_PHRASES = (
    "尚未連線", "已超過等待時間", "請重新登入", "請完成身分驗證",
    "伺服器暫時無法使用", "請確認網路連線",
)
HOLDOUT_PROFILES = (
    ("bold", 320, 72, "msjhbd.ttc", 18, 220, 45),
    ("small_kai", 256, 64, "kaiu.ttf", 14, 45, 138),
)
MODEL_CACHE = Path(__file__).resolve().parents[1] / "runtime" / "ocr-models"


@dataclass(frozen=True)
class Sample:
    label: str
    expected: str
    pixels: np.ndarray


def make_samples(font_dir, phrases, profiles):
    samples = []
    for label, width, height, font_name, size, background, foreground in profiles:
        font = ImageFont.truetype(font_dir / font_name, size)
        for phrase in phrases:
            image = Image.new("RGB", (width, height), (background,) * 3)
            ImageDraw.Draw(image).text((width // 2, height // 2), phrase, fill=(foreground,) * 3,
                                       font=font, anchor="mm")
            samples.append(Sample(label, phrase, np.asarray(image)))

        for index in range(4):
            image = Image.new("RGB", (width, height), (background,) * 3)
            draw = ImageDraw.Draw(image)
            ink = (foreground,) * 3
            if index == 1:
                draw.rounded_rectangle((12, 10, width - 13, height - 11), 8, outline=ink, width=2)
            elif index == 2:
                for x in range(28, width - 28, 32):
                    draw.ellipse((x, height // 2 - 6, x + 12, height // 2 + 6), outline=ink, width=2)
            elif index == 3:
                for x in range(28, width - 28, 32):
                    draw.line((x, height // 2 - 8, x + 12, height // 2 + 8), fill=ink, width=2)
                    draw.line((x + 12, height // 2 - 8, x, height // 2 + 8), fill=ink, width=2)
            samples.append(Sample(f"{label}/negative-{index}", "", np.asarray(image)))
    return samples


def edit_distance(expected, actual):
    distances = list(range(len(actual) + 1))
    for index, target in enumerate(expected, start=1):
        updated = [index]
        for offset, char in enumerate(actual, start=1):
            updated.append(min(distances[offset] + 1, updated[-1] + 1,
                               distances[offset - 1] + (target != char)))
        distances = updated
    return distances[-1]


def report_quality(samples, outputs):
    exact = 0
    errors = 0
    total_characters = 0
    false_positives = 0
    false_phrase_matches = 0
    positives = sum(bool(item.expected) for item in samples)
    phrases = {item.expected for item in samples if item.expected}
    for item, result in zip(samples, outputs, strict=True):
        texts = result.txts if result.txts is not None else ()
        actual = "".join("".join(text.split()) for text in texts)
        if item.expected:
            exact += actual == item.expected
            errors += edit_distance(item.expected, actual)
            total_characters += len(item.expected)
        else:
            false_positives += bool(actual)
            false_phrase_matches += actual in phrases
        if actual != item.expected:
            scores = result.scores if result.scores is not None else ()
            print(f"  {item.label}: expected={item.expected!r} actual={actual!r} "
                  f"scores={[round(score, 3) for score in scores]}", flush=True)
    print(f"Exact: {exact}/{positives}; character error rate: "
          f"{errors}/{total_characters} ({errors / total_characters:.2%}); "
          f"negative ROIs with text: {false_positives}/{len(samples) - positives}; "
          f"negative ROIs matching a fixture phrase: {false_phrase_matches}", flush=True)


def report_latency(label, times):
    p50, p95, p99 = np.percentile(times, (50, 95, 99))
    print(f"{label} {len(times)} calls: mean={np.mean(times):.3f}, P50={p50:.3f}, "
          f"P95={p95:.3f}, P99={p99:.3f}, max={max(times):.3f} ms", flush=True)


def make_engine(model, threads, box_thresh):
    params = {
        "Global.use_cls": False,
        "Global.log_level": "error",
        "Global.text_score": 0.5,
        "Det.limit_type": "max",
        "Det.limit_side_len": 640,
        "Det.box_thresh": box_thresh,
        "Rec.lang_type": LangRec.CHINESE_CHT,
        "EngineConfig.onnxruntime.intra_op_num_threads": threads,
        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    }
    if model == "v4-cht":
        params.update({
            "Global.model_root_dir": str(MODEL_CACHE),
            "Det.ocr_version": OCRVersion.PPOCRV4,
            "Det.model_type": ModelType.MOBILE,
            "Rec.ocr_version": OCRVersion.PPOCRV4,
            "Rec.model_type": ModelType.MOBILE,
        })
    else:
        params.update({
            "Det.ocr_version": OCRVersion.PPOCRV6,
            "Det.model_type": ModelType.SMALL,
            "Rec.ocr_version": OCRVersion.PPOCRV6,
            "Rec.model_type": ModelType.SMALL,
        })
    return RapidOCR(params=params)


def warm_engine(engine, pixels):
    for _ in range(3):
        warm = engine(pixels)
        if not warm.txts:
            raise RuntimeError("Could not initialize OCR with a readable warm-up sample")
    for model in (engine.text_det, engine.text_rec):
        providers = model.session.session.get_providers()
        if providers != ["CPUExecutionProvider"]:
            raise RuntimeError(f"Unexpected ONNX Runtime providers: {providers}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("v4-cht", "v6-small"), required=True)
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--box-thresh", type=float, default=0.5)
    parser.add_argument("--holdout", action="store_true", help="Use different phrases and fonts")
    args = parser.parse_args()
    if args.rounds < 1 or args.threads < 1:
        parser.error("--rounds and --threads must be positive")
    if not 0 < args.box_thresh <= 1:
        parser.error("--box-thresh must be in (0, 1]")

    phrases, profiles = (HOLDOUT_PHRASES, HOLDOUT_PROFILES) if args.holdout else (PHRASES, PROFILES)
    samples = make_samples(Path(os.environ["WINDIR"]) / "Fonts", phrases, profiles)
    engine = make_engine(args.model, args.threads, args.box_thresh)
    warm_engine(engine, samples[0].pixels)
    print(f"{args.model}: ONNX Runtime CPU, intra-op={args.threads}, inter-op=1, "
          f"text_score={engine.text_score}, box_thresh={args.box_thresh}, rounds={args.rounds}", flush=True)

    outputs, positive_times, negative_times = [], [], []
    slowest = (0.0, "")
    for repeat in range(args.rounds):
        for item in samples:
            start = perf_counter()
            output = engine(item.pixels)
            elapsed = (perf_counter() - start) * 1000
            times = positive_times if item.expected else negative_times
            times.append(elapsed)
            slowest = max(slowest, (elapsed, item.label))
            if repeat == 0:
                outputs.append(output)
    report_quality(samples, outputs)
    report_latency("Text ROIs", positive_times)
    report_latency("Non-text ROIs", negative_times)
    print(f"Slowest sample: {slowest[1]} ({slowest[0]:.3f} ms)", flush=True)


if __name__ == "__main__":
    main()
