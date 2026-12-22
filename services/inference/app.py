from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import time
from pathlib import Path
from typing import Protocol, TypeVar

import numpy as np
from fastapi import FastAPI, File, HTTPException, UploadFile, Response
from PIL import Image

from shared.indywatch.config import AppConfig
from shared.indywatch.schemas import DetectResponse, Detection

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
logger = logging.getLogger("indywatch.inference")

app = FastAPI(title="IndyWatch Inference", version="0.1.0")


class Detector(Protocol):
    model: str
    version: str

    def detect(self, image: Image.Image) -> list[Detection]: ...


class NanoDetNCNN:
    """NanoDet-M NCNN adapter; model files are mounted, never stored in git."""

    model = "nanodet-m"

    def __init__(
        self,
        model_dir: Path,
        input_size: int = 320,
        threads: int = 2,
        threshold: float = 0.5,
        target_classes: tuple[str, ...] | list[str] = ("cat", "dog"),
    ):
        try:
            import ncnn
        except ImportError as exc:
            raise RuntimeError("install the inference extra to enable NCNN") from exc
        self.ncnn = ncnn
        self.input_size = input_size
        self.threshold = threshold
        self.net = ncnn.Net()
        self.net.opt.num_threads = threads
        param = model_dir / "model.ncnn.param"
        weights = model_dir / "model.ncnn.bin"
        if not param.is_file() or not weights.is_file():
            raise RuntimeError(f"NCNN model files are missing from {model_dir}")
        if self.net.load_param(str(param)) != 0 or self.net.load_model(str(weights)) != 0:
            raise RuntimeError("NCNN could not load model files")
        meta_path = model_dir / "metadata.json"
        self.metadata = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        self.version = str(self.metadata.get("version", "unversioned"))
        self.class_names = self.metadata.get("class_names", COCO_CLASSES)
        missing = [name for name in target_classes if name not in self.class_names]
        if missing:
            raise RuntimeError(
                f"model class names do not include target classes {missing}; "
                "provide metadata.json with class_names or adjust inference.target_classes"
            )
        self.target_indices = {self.class_names.index(name) for name in target_classes}
        self.class_count = len(self.class_names)
        self.input_name = self.metadata.get("input_name", self.net.input_names()[0])
        self.output_names = self.metadata.get("output_names", self.net.output_names())
        # PIL pixels are RGB. NanoDet's conventional mean/std values are BGR,
        # so reverse their channel order for the RGB NCNN input.
        self.mean = np.asarray(
            self.metadata.get("mean", [123.675, 116.28, 103.53]), dtype=np.float32
        )
        std = np.asarray(self.metadata.get("std", [58.395, 57.12, 57.375]), dtype=np.float32)
        self.norm = 1.0 / std

    def detect(self, image: Image.Image) -> list[Detection]:
        image = image.convert("RGB")
        original_w, original_h = image.size
        ratio = min(self.input_size / original_w, self.input_size / original_h)
        resized_w, resized_h = round(original_w * ratio), round(original_h * ratio)
        resized = image.resize((resized_w, resized_h), Image.Resampling.BILINEAR)
        canvas = Image.new("RGB", (self.input_size, self.input_size), (114, 114, 114))
        offset_x = (self.input_size - resized_w) // 2
        offset_y = (self.input_size - resized_h) // 2
        canvas.paste(resized, (offset_x, offset_y))
        pixels = np.asarray(canvas, dtype=np.uint8)
        mat = self.ncnn.Mat.from_pixels(
            pixels, self.ncnn.Mat.PixelType.PIXEL_RGB, self.input_size, self.input_size
        )
        mat.substract_mean_normalize(self.mean.tolist(), self.norm.tolist())
        extractor = self.net.create_extractor()
        if extractor.input(self.input_name, mat) != 0:
            raise RuntimeError("NCNN input failed")
        outputs = []
        for name in self.output_names:
            result, output = extractor.extract(name)
            if result != 0:
                raise RuntimeError(f"NCNN output {name} failed")
            outputs.append(output.numpy())
        raw: list[tuple[float, float, float, float, float, int]] = []
        strides = (8, 16, 32)
        if len(outputs) < 6:
            raise RuntimeError("model is not a NanoDet three-level detector")
        for level, stride in enumerate(strides):
            class_output = np.asarray(outputs[level * 2], dtype=np.float32)
            distribution_output = np.asarray(outputs[level * 2 + 1], dtype=np.float32)
            # NanoDet's NCNN outputs have one row per grid cell and channels
            # in the last dimension. Transpose them explicitly; reshaping the
            # rows as (classes, cells) interleaves scores from different cells.
            if class_output.ndim != 2 or self.class_count not in class_output.shape:
                raise RuntimeError("unexpected NanoDet class output shape")
            classes = class_output.T if class_output.shape[1] == self.class_count else class_output
            if distribution_output.ndim != 2 or 32 not in distribution_output.shape:
                raise RuntimeError("unexpected NanoDet box output shape")
            if distribution_output.shape[1] == 32:
                distributions = distribution_output.reshape(-1, 4, 8).transpose(1, 2, 0)
            else:
                distributions = distribution_output.reshape(4, 8, -1)
            grid_w = self.input_size // stride
            grid_h = self.input_size // stride
            count = min(grid_w * grid_h, classes.shape[1], distributions.shape[2])
            for index in range(count):
                scores = classes[:, index]
                class_id = int(np.argmax(scores))
                score = float(scores[class_id])
                if class_id not in self.target_indices or score < self.threshold:
                    continue
                distances = []
                for side in range(4):
                    logits = distributions[side, :, index]
                    logits = logits - float(np.max(logits))
                    probabilities = np.exp(logits)
                    probabilities /= max(float(np.sum(probabilities)), 1e-12)
                    distances.append(float(np.dot(probabilities, np.arange(8, dtype=np.float32))))
                row, col = divmod(index, grid_w)
                cx, cy = (col + 0.5) * stride, (row + 0.5) * stride
                left, top, right, bottom = (distance * stride for distance in distances)
                x1 = max(0.0, min(self.input_size, cx - left))
                y1 = max(0.0, min(self.input_size, cy - top))
                x2 = max(0.0, min(self.input_size, cx + right))
                y2 = max(0.0, min(self.input_size, cy + bottom))
                x1 = max(0.0, min(1.0, (x1 - offset_x) / max(resized_w, 1)))
                x2 = max(0.0, min(1.0, (x2 - offset_x) / max(resized_w, 1)))
                y1 = max(0.0, min(1.0, (y1 - offset_y) / max(resized_h, 1)))
                y2 = max(0.0, min(1.0, (y2 - offset_y) / max(resized_h, 1)))
                raw.append((x1, y1, x2, y2, score, class_id))
        raw.sort(key=lambda result: result[4], reverse=True)
        kept: list[tuple[float, float, float, float, float, int]] = []
        for candidate in raw:
            if all(iou(candidate, other) < 0.5 for other in kept):
                kept.append(candidate)
        return [
            Detection.model_validate(
                {"class": self.class_names[item[5]], "confidence": item[4], "bbox": item[:4]}
            )
            for item in kept[:50]
        ]


def iou(a, b) -> float:
    left, top = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[2], b[2]), min(a[3], b[3])
    intersection = max(0, right - left) * max(0, bottom - top)
    area_a = max(0, a[2] - a[0]) * max(0, a[3] - a[1])
    area_b = max(0, b[2] - b[0]) * max(0, b[3] - b[1])
    return intersection / max(area_a + area_b - intersection, 1e-12)


COCO_CLASSES = [
    "person",
    "bicycle",
    "car",
    "motorcycle",
    "airplane",
    "bus",
    "train",
    "truck",
    "boat",
    "traffic light",
    "fire hydrant",
    "stop sign",
    "parking meter",
    "bench",
    "bird",
    "cat",
    "dog",
    "horse",
    "sheep",
    "cow",
    "elephant",
    "bear",
    "zebra",
    "giraffe",
    "backpack",
    "umbrella",
    "handbag",
    "tie",
    "suitcase",
    "frisbee",
    "skis",
    "snowboard",
    "sports ball",
    "kite",
    "baseball bat",
    "baseball glove",
    "skateboard",
    "surfboard",
    "tennis racket",
    "bottle",
    "wine glass",
    "cup",
    "fork",
    "knife",
    "spoon",
    "bowl",
    "banana",
    "apple",
    "sandwich",
    "orange",
    "broccoli",
    "carrot",
    "hot dog",
    "pizza",
    "donut",
    "cake",
    "chair",
    "couch",
    "potted plant",
    "bed",
    "dining table",
    "toilet",
    "tv",
    "laptop",
    "mouse",
    "remote",
    "keyboard",
    "cell phone",
    "microwave",
    "oven",
    "toaster",
    "sink",
    "refrigerator",
    "book",
    "clock",
    "vase",
    "scissors",
    "teddy bear",
    "hair drier",
    "toothbrush",
]


_T = TypeVar("_T", int, float)


def _config_or_legacy_env(name: str, yaml_key: str, config_value: _T, cast: type[_T]) -> _T:
    """Prefer settings.yaml; honor the legacy environment override with a warning."""
    raw = os.environ.get(name)
    if raw is None:
        return cast(config_value)
    logger.warning(
        "%s environment variable is deprecated; configure inference.%s in the settings file instead "
        "(honoring %s for now)",
        name,
        yaml_key,
        raw,
    )
    try:
        return cast(raw)
    except ValueError:
        logger.warning(
            "ignoring invalid %s=%r; using the settings file value %s", name, raw, config_value
        )
        return cast(config_value)


APP_CONFIG = AppConfig.load()
TARGET_CLASSES = APP_CONFIG.inference.target_classes
# The MODEL_DIR environment variable wins for ad-hoc container overrides.
MODEL_DIR = Path(os.environ.get("MODEL_DIR") or APP_CONFIG.inference.model_dir)
INPUT_SIZE = _config_or_legacy_env(
    "MODEL_INPUT_SIZE", "input_size", APP_CONFIG.inference.input_size, int
)
THREADS = _config_or_legacy_env("NCNN_THREADS", "threads", APP_CONFIG.inference.threads, int)
THRESHOLD = _config_or_legacy_env(
    "DETECTION_THRESHOLD", "confidence", APP_CONFIG.inference.confidence, float
)
detector: Detector | None = None
load_error: str | None = None
inference_lock = asyncio.Semaphore(1)
try:
    detector = NanoDetNCNN(MODEL_DIR, INPUT_SIZE, THREADS, THRESHOLD, TARGET_CLASSES)
except Exception as exc:
    load_error = f"{type(exc).__name__}: {exc}"


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def ready():
    if detector is None:
        raise HTTPException(503, load_error or "detector unavailable")
    return {"status": "ready"}


@app.get("/v1/models")
def models():
    if detector is None:
        return {"ready": False, "error": load_error}
    return {
        "ready": True,
        "models": [{"name": detector.model, "version": detector.version, "input_size": INPUT_SIZE}],
    }


@app.get("/metrics")
def metrics():
    return Response(
        content="indywatch_detector_ready " + ("1\n" if detector else "0\n"),
        media_type="text/plain",
    )


@app.post("/v1/detect", response_model=DetectResponse)
async def detect(image: UploadFile = File(...)):
    if detector is None:
        raise HTTPException(503, load_error or "detector unavailable")
    if image.content_type not in ("image/jpeg", "image/jpg"):
        raise HTTPException(400, "image must be JPEG")
    content = await image.read(8 * 1024 * 1024 + 1)
    if len(content) > 8 * 1024 * 1024:
        raise HTTPException(413, "image too large")
    try:
        decoded = Image.open(io.BytesIO(content))
        decoded.verify()
        decoded = Image.open(io.BytesIO(content))
        if decoded.width * decoded.height > 16_000_000:
            raise HTTPException(413, "image dimensions too large")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, "invalid JPEG image") from exc
    started = time.perf_counter()
    try:
        await asyncio.wait_for(inference_lock.acquire(), timeout=0.05)
    except TimeoutError as exc:
        raise HTTPException(503, "detector busy") from exc
    try:
        detections = await asyncio.to_thread(detector.detect, decoded)
    finally:
        inference_lock.release()
    elapsed = (time.perf_counter() - started) * 1000
    return DetectResponse(
        model=detector.model,
        model_version=detector.version,
        inference_ms=elapsed,
        detections=detections,
    )
