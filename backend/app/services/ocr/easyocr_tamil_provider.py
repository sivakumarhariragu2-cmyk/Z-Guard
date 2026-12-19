import importlib.util
from pathlib import Path
import string
from typing import List, Optional
import numpy as np

from app.core.config import get_settings
from app.services.ocr.base import OcrLine, OcrProvider, OcrResult


class EasyOcrTamilProvider(OcrProvider):
    """
    Offline Tamil + alphanumeric OCR provider via EasyOCR ('ta' model).
    Applies runtime fix for EasyOCR 1.7.2's truncated tamil_g1 character list
    using the complete 47-character Tamil table from ta_char.txt (142 total classes).
    """

    name = "easyocr_tamil"
    _reader = None

    def _cache_dir(self) -> Path:
        return get_settings().resolved_easyocr_cache_dir

    def _has_cached_weights(self, cache: Path) -> bool:
        return (cache / "tamil.pth").exists() and (cache / "craft_mlt_25k.pth").exists()

    def is_available(self) -> bool:
        if importlib.util.find_spec("easyocr") is None:
            return False
        settings = get_settings()
        return self._has_cached_weights(self._cache_dir()) or bool(settings.allow_model_download)

    def unavailable_reason(self) -> str:
        if importlib.util.find_spec("easyocr") is None:
            return (
                "EasyOCR package is not installed; Tamil local OCR is unavailable. "
                "Use Sarvam Cloud OCR or install easyocr."
            )
        return (
            f"EasyOCR Tamil model weights are not available in '{self._cache_dir()}' "
            "(ZGUARD_ALLOW_MODEL_DOWNLOAD=false). Mount preloaded Tamil weights under "
            "ZGUARD_MODEL_CACHE_DIR, enable ZGUARD_ALLOW_MODEL_DOWNLOAD=true, or use "
            "Sarvam Cloud OCR / other available OCR engines."
        )

    def _get_reader(self):
        if EasyOcrTamilProvider._reader is None:
            import os
            import easyocr
            from easyocr.config import recognition_models

            char_path = os.path.join(os.path.dirname(easyocr.__file__), "character", "ta_char.txt")
            with open(char_path, encoding="utf-8") as f:
                ta_chars = f.read().replace("\n", "")
            g1 = recognition_models["gen1"]["tamil_g1"]
            g1["characters"] = g1["symbols"] + string.ascii_lowercase + string.ascii_uppercase + ta_chars

            cache = self._cache_dir()
            cache.mkdir(parents=True, exist_ok=True)
            allow_dl = bool(get_settings().allow_model_download) and not self._has_cached_weights(cache)
            EasyOcrTamilProvider._reader = easyocr.Reader(
                ["ta"],
                gpu=False,
                model_storage_directory=str(cache),
                download_enabled=allow_dl,
                verbose=False,
            )
        return EasyOcrTamilProvider._reader

    def recognize(self, image_rgb: np.ndarray) -> OcrResult:
        if not self.is_available():
            return OcrResult(
                engine=self.name,
                text="",
                needs_review=True,
                warnings=[self.unavailable_reason()],
            )

        import torch

        try:
            reader = self._get_reader()
            with torch.inference_mode():
                raw = reader.readtext(image_rgb, canvas_size=1280, batch_size=8)
        except Exception as exc:
            return OcrResult(
                engine=self.name,
                text="",
                needs_review=True,
                warnings=[
                    f"EasyOCR Tamil could not initialize or process this document ({type(exc).__name__}). "
                    "Falling back to other available OCR engines."
                ],
            )
        if not raw:
            return OcrResult(
                engine=self.name,
                text="",
                lines=[],
                average_confidence=0.0,
                needs_review=True,
                warnings=["No text detected by EasyOCR Tamil."],
            )

        lines: List[OcrLine] = []
        confs: List[float] = []
        for bbox_raw, text, conf in raw:
            bbox = [[float(pt[0]), float(pt[1])] for pt in bbox_raw]
            c = float(conf)
            lines.append(OcrLine(text=str(text), confidence=round(c, 4), bbox=bbox))
            confs.append(c)

        avg_conf: Optional[float] = round(sum(confs) / len(confs), 4) if confs else None
        needs_review = avg_conf is None or avg_conf < 0.70
        warnings = (
            [f"EasyOCR Tamil confidence ({avg_conf:.0%}) below 70%. Manual review recommended."]
            if needs_review and avg_conf is not None
            else []
        )

        return OcrResult(
            engine=self.name,
            text="\n".join(ln.text for ln in lines),
            lines=lines,
            average_confidence=avg_conf,
            needs_review=needs_review,
            warnings=warnings,
        )
