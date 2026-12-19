import importlib.util
from pathlib import Path
from typing import List
import numpy as np
from PIL import Image

from app.core.config import get_settings
from app.services.ocr.base import OcrLine, OcrProvider, OcrResult

_TROCR_REPO = "microsoft/trocr-small-handwritten"


class TrOcrHandwritingProvider(OcrProvider):
    """Offline English handwriting OCR provider via microsoft/trocr-small-handwritten."""

    name = "trocr_handwritten"
    _processor = None
    _model = None

    def _hf_hub_dir(self) -> Path:
        return get_settings().resolved_hf_hub_cache_dir

    def _has_cached_weights(self, cache_dir: Path) -> bool:
        return (cache_dir / f"models--{_TROCR_REPO.replace('/', '--')}").exists()

    def is_available(self) -> bool:
        if importlib.util.find_spec("transformers") is None or importlib.util.find_spec("torch") is None:
            return False
        settings = get_settings()
        return self._has_cached_weights(self._hf_hub_dir()) or bool(settings.allow_model_download)

    def _get_model(self):
        if TrOcrHandwritingProvider._processor is None or TrOcrHandwritingProvider._model is None:
            from transformers import TrOCRProcessor, VisionEncoderDecoderModel

            hub_dir = self._hf_hub_dir()
            hub_dir.mkdir(parents=True, exist_ok=True)
            local_only = not (
                bool(get_settings().allow_model_download) and not self._has_cached_weights(hub_dir)
            )
            TrOcrHandwritingProvider._processor = TrOCRProcessor.from_pretrained(
                _TROCR_REPO,
                cache_dir=str(hub_dir),
                local_files_only=local_only,
            )
            TrOcrHandwritingProvider._model = VisionEncoderDecoderModel.from_pretrained(
                _TROCR_REPO,
                cache_dir=str(hub_dir),
                local_files_only=local_only,
            )
        return TrOcrHandwritingProvider._processor, TrOcrHandwritingProvider._model

    def recognize_crop(self, crop_rgb: np.ndarray) -> str:
        results = self.recognize_crops([crop_rgb])
        return results[0] if results else ""

    def recognize_crops(self, crops_rgb: List[np.ndarray], batch_size: int = 8) -> List[str]:
        if not crops_rgb:
            return []
        import torch

        try:
            processor, model = self._get_model()
        except Exception:
            return [""] * len(crops_rgb)
        out: List[str] = []
        with torch.inference_mode():
            for i in range(0, len(crops_rgb), batch_size):
                batch = [Image.fromarray(c).convert("RGB") for c in crops_rgb[i : i + batch_size]]
                pixel_values = processor(images=batch, return_tensors="pt").pixel_values
                generated_ids = model.generate(pixel_values, max_new_tokens=48)
                decoded = processor.batch_decode(generated_ids, skip_special_tokens=True)
                out.extend(text.strip() for text in decoded)
        return out

    def recognize(self, image_rgb: np.ndarray) -> OcrResult:
        if not self.is_available():
            return OcrResult(
                engine=self.name,
                text="",
                needs_review=True,
                warnings=["TrOCR English handwriting model is not cached locally."],
            )
        text = self.recognize_crop(image_rgb)
        h, w = image_rgb.shape[:2]
        bbox = [[0.0, 0.0], [float(w), 0.0], [float(w), float(h)], [0.0, float(h)]]
        lines: List[OcrLine] = [OcrLine(text=text, confidence=0.75, bbox=bbox)] if text else []
        return OcrResult(
            engine=self.name,
            text=text,
            lines=lines,
            average_confidence=0.75 if text else 0.0,
            needs_review=True,  # Handwritten OCR always flagged for operator review
            warnings=["Handwritten OCR output should be verified by human review."] if text else ["No text recognized."],
        )
