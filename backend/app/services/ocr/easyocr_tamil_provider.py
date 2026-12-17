import importlib.util
from pathlib import Path
import string
from typing import List, Optional
import numpy as np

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
        # Resolve backend/.ocr_cache relative to this file
        backend_root = Path(__file__).resolve().parents[3]
        local_cache = backend_root / ".ocr_cache"
        if (local_cache / "tamil.pth").exists() and (local_cache / "craft_mlt_25k.pth").exists():
            return local_cache
        return Path.home() / ".EasyOCR" / "model"

    def is_available(self) -> bool:
        if importlib.util.find_spec("easyocr") is None:
            return False
        cache = self._cache_dir()
        return (cache / "tamil.pth").exists() and (cache / "craft_mlt_25k.pth").exists()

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
            EasyOcrTamilProvider._reader = easyocr.Reader(
                ["ta"],
                gpu=False,
                model_storage_directory=str(cache),
                download_enabled=False,
                verbose=False,
            )
        return EasyOcrTamilProvider._reader

    def recognize(self, image_rgb: np.ndarray) -> OcrResult:
        if not self.is_available():
            return OcrResult(
                engine=self.name,
                text="",
                needs_review=True,
                warnings=["EasyOCR Tamil model is not available in cache."],
            )

        import torch

        reader = self._get_reader()
        with torch.inference_mode():
            raw = reader.readtext(image_rgb, canvas_size=1280, batch_size=8)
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
