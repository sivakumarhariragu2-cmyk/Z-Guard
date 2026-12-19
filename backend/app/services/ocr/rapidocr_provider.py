import importlib.util
from typing import List, Optional
import numpy as np

from app.services.ocr.base import OcrLine, OcrProvider, OcrResult


class RapidOcrProvider(OcrProvider):
    """PaddleOCR-based ONNX OCR engine via rapidocr_onnxruntime."""

    name = "rapidocr"
    _engine = None

    def is_available(self) -> bool:
        return importlib.util.find_spec("rapidocr_onnxruntime") is not None

    def _get_engine(self):
        if RapidOcrProvider._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            RapidOcrProvider._engine = RapidOCR()
        return RapidOcrProvider._engine

    def recognize(self, image_rgb: np.ndarray) -> OcrResult:
        if not self.is_available():
            return OcrResult(
                engine=self.name,
                text="",
                needs_review=True,
                warnings=["RapidOCR engine is not installed."],
            )

        try:
            engine = self._get_engine()
            raw_result, _ = engine(image_rgb)
        except Exception as exc:
            return OcrResult(
                engine=self.name,
                text="",
                needs_review=True,
                warnings=[
                    f"RapidOCR could not initialize or process this document ({type(exc).__name__}). "
                    "Falling back to other available OCR engines."
                ],
            )
        if not raw_result:
            return OcrResult(
                engine=self.name,
                text="",
                lines=[],
                average_confidence=0.0,
                needs_review=True,
                warnings=["No text detected by OCR on this page/image."],
            )

        lines: List[OcrLine] = []
        confidences: List[float] = []
        for item in raw_result:
            bbox, text, conf_raw = item[0], str(item[1]), float(item[2])
            lines.append(OcrLine(text=text, confidence=round(conf_raw, 4), bbox=bbox))
            confidences.append(conf_raw)

        avg_conf: Optional[float] = (
            round(sum(confidences) / len(confidences), 4) if confidences else None
        )
        warnings: List[str] = []
        low_conf_count = sum(1 for c in confidences if c < 0.70)
        needs_review = False

        if avg_conf is not None and avg_conf < 0.70:
            needs_review = True
            warnings.append(
                f"Low average OCR confidence ({avg_conf:.0%}). Manual review recommended."
            )
        elif low_conf_count > 0:
            needs_review = True
            warnings.append(
                f"{low_conf_count} text line(s) below 70% confidence. Manual review recommended."
            )

        return OcrResult(
            engine=self.name,
            text="\n".join(line.text for line in lines),
            lines=lines,
            average_confidence=avg_conf,
            needs_review=needs_review,
            warnings=warnings,
        )
