import importlib.util
import shutil
import numpy as np

from app.services.ocr.base import OcrProvider, OcrResult


class TesseractProvider(OcrProvider):
    """Optional Tesseract OCR provider (requires pytesseract + system tesseract binary)."""

    name = "tesseract"

    def is_available(self) -> bool:
        return (
            importlib.util.find_spec("pytesseract") is not None
            and shutil.which("tesseract") is not None
        )

    def recognize(self, image_rgb: np.ndarray) -> OcrResult:
        if not self.is_available():
            return OcrResult(
                engine=self.name,
                text="",
                needs_review=True,
                warnings=["Tesseract binary or pytesseract is not available."],
            )
        import pytesseract

        text = pytesseract.image_to_string(image_rgb)
        return OcrResult(
            engine=self.name,
            text=text.strip(),
            average_confidence=None,
            needs_review=not bool(text.strip()),
            warnings=[] if text.strip() else ["Tesseract returned empty text."],
        )
