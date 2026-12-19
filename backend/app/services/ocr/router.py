from concurrent.futures import ThreadPoolExecutor
import re
from typing import List, Optional
import numpy as np

from app.services.ocr.base import OcrLine, OcrProvider, OcrResult
from app.services.ocr.easyocr_tamil_provider import EasyOcrTamilProvider
from app.services.ocr.rapidocr_provider import RapidOcrProvider
from app.services.ocr.tesseract_provider import TesseractProvider
from app.services.ocr.trocr_handwriting_provider import TrOcrHandwritingProvider

_TAMIL_CHAR_RE = re.compile(r"[\u0B80-\u0BFF]")


def _bbox_rect(bbox: List[List[float]]) -> tuple[float, float, float, float]:
    xs = [pt[0] for pt in bbox]
    ys = [pt[1] for pt in bbox]
    return min(xs), min(ys), max(xs), max(ys)


def _iou(b1: List[List[float]], b2: List[List[float]]) -> float:
    x0_1, y0_1, x1_1, y1_1 = _bbox_rect(b1)
    x0_2, y0_2, x1_2, y1_2 = _bbox_rect(b2)
    ix0, iy0 = max(x0_1, x0_2), max(y0_1, y0_2)
    ix1, iy1 = min(x1_1, x1_2), min(y1_1, y1_2)
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    if inter <= 0:
        return 0.0
    area1 = max(1.0, (x1_1 - x0_1) * (y1_1 - y0_1))
    area2 = max(1.0, (x1_2 - x0_2) * (y1_2 - y0_2))
    return inter / (area1 + area2 - inter)


def _crop_bbox(image_rgb: np.ndarray, bbox: List[List[float]], pad: int = 8) -> np.ndarray:
    x0, y0, x1, y1 = _bbox_rect(bbox)
    h, w = image_rgb.shape[:2]
    cx0 = max(0, int(round(x0)) - pad)
    cy0 = max(0, int(round(y0)) - pad)
    cx1 = min(w, int(round(x1)) + pad)
    cy1 = min(h, int(round(y1)) + pad)
    return image_rgb[cy0:cy1, cx0:cx1]


class OcrRouter:
    """
    Automatic multilingual & handwriting OCR router:
    - RapidOCR: fast printed English/alphanumeric OCR
    - EasyOCR (Tamil): automatic Tamil script detection & recognition
    - TrOCR (small-handwritten): English handwriting refinement for cursive/uncertain lines
    Preserves exact line bounding boxes and flags uncertain handwriting for manual review.
    """

    def __init__(self, providers: List[OcrProvider] | None = None):
        self.rapid = RapidOcrProvider()
        self.tamil = EasyOcrTamilProvider()
        self.trocr = TrOcrHandwritingProvider()
        self.tesseract = TesseractProvider()
        self.providers = providers or [self.rapid, self.tamil, self.trocr, self.tesseract]

    def available_engines(self) -> List[str]:
        return [p.name for p in self.providers if p.is_available()]

    def run_ocr(
        self,
        image_rgb: np.ndarray,
        preferred_engine: str | None = None,
        enable_tamil: bool = True,
        enable_handwriting: bool = True,
    ) -> OcrResult:
        fallback_warnings: List[str] = []
        if preferred_engine:
            for p in self.providers:
                if p.name == preferred_engine:
                    if p.is_available():
                        pref_res = p.recognize(image_rgb)
                        if pref_res.lines or pref_res.text:
                            return pref_res
                        fallback_warnings.extend(pref_res.warnings)
                        break
                    if preferred_engine == self.tamil.name:
                        fallback_warnings.append(self.tamil.unavailable_reason())
                    else:
                        fallback_warnings.append(
                            f"Requested OCR provider '{preferred_engine}' is unavailable; falling back to available OCR engines."
                        )
                    break

        has_rapid = self.rapid.is_available() and preferred_engine != self.rapid.name
        has_tamil = enable_tamil and self.tamil.is_available() and preferred_engine != self.tamil.name
        if enable_tamil and not has_tamil and not fallback_warnings:
            fallback_warnings.append(self.tamil.unavailable_reason())
        if has_rapid and has_tamil:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_rapid = pool.submit(self.rapid.recognize, image_rgb)
                f_tamil = pool.submit(self.tamil.recognize, image_rgb)
                rapid_res = f_rapid.result()
                tamil_res = f_tamil.result()
        else:
            rapid_res = self.rapid.recognize(image_rgb) if has_rapid else None
            tamil_res = self.tamil.recognize(image_rgb) if has_tamil else None

        merged_lines: List[OcrLine] = []
        engines_used: set[str] = set()
        warnings: List[str] = list(fallback_warnings)
        if rapid_res and not rapid_res.lines and rapid_res.warnings:
            for w in rapid_res.warnings:
                if w not in warnings:
                    warnings.append(w)
        if tamil_res and not tamil_res.lines and tamil_res.warnings:
            for w in tamil_res.warnings:
                if w not in warnings:
                    warnings.append(w)
        handwriting_flagged = False

        # 1. Collect strong Tamil lines from EasyOCR(ta)
        tamil_boxes: List[OcrLine] = []
        other_craft_boxes: List[OcrLine] = []
        if tamil_res:
            for ln in tamil_res.lines:
                has_tamil = bool(_TAMIL_CHAR_RE.search(ln.text))
                if has_tamil and ln.confidence >= 0.25:
                    tamil_boxes.append(ln)
                    engines_used.add("easyocr_tamil")
                elif ln.bbox is not None:
                    other_craft_boxes.append(ln)

        merged_lines.extend(tamil_boxes)

        # 2. Evaluate RapidOCR lines (skip regions already covered by Tamil lines)
        trocr_available = enable_handwriting and self.trocr.is_available()
        rapid_lines = rapid_res.lines if rapid_res else []
        uncertain_rapid: List[tuple[int, OcrLine, np.ndarray]] = []
        filtered_rapid: List[OcrLine] = []
        for r_ln in rapid_lines:
            if r_ln.bbox and any(_iou(r_ln.bbox, t_ln.bbox) > 0.25 for t_ln in tamil_boxes if t_ln.bbox):
                continue
            idx_pos = len(filtered_rapid)
            filtered_rapid.append(r_ln)
            if trocr_available and r_ln.bbox is not None and r_ln.confidence < 0.75:
                x0, y0, x1, y1 = _bbox_rect(r_ln.bbox)
                if (x1 - x0) >= 14 and (y1 - y0) >= 10:
                    crop = _crop_bbox(image_rgb, r_ln.bbox)
                    if crop.size > 0:
                        uncertain_rapid.append((idx_pos, r_ln, crop))

        # 3. Collect remaining CRAFT regions missed by RapidOCR & not Tamil
        craft_candidates: List[tuple[OcrLine, np.ndarray]] = []
        for c_ln in other_craft_boxes:
            if c_ln.bbox is None or not trocr_available:
                continue
            already_covered = any(
                m.bbox is not None and _iou(c_ln.bbox, m.bbox) > 0.20
                for m in (merged_lines + filtered_rapid)
            )
            if already_covered:
                continue
            x0, y0, x1, y1 = _bbox_rect(c_ln.bbox)
            if (x1 - x0) >= 18 and (y1 - y0) >= 10:
                crop = _crop_bbox(image_rgb, c_ln.bbox)
                if crop.size > 0:
                    craft_candidates.append((c_ln, crop))

        # Batch-run TrOCR across all candidate crops in minimal forward passes
        all_crops = [c for _, _, c in uncertain_rapid] + [c for _, c in craft_candidates]
        hw_texts = self.trocr.recognize_crops(all_crops) if all_crops else []
        rapid_hw_map: dict[int, str] = {}
        for i, (idx_pos, _, _) in enumerate(uncertain_rapid):
            rapid_hw_map[idx_pos] = hw_texts[i] if i < len(hw_texts) else ""

        for idx_pos, r_ln in enumerate(filtered_rapid):
            hw_text = rapid_hw_map.get(idx_pos, "")
            if hw_text and not ("@" in r_ln.text and "@" not in hw_text):
                merged_lines.append(
                    OcrLine(
                        text=hw_text,
                        confidence=round(min(0.80, max(0.65, r_ln.confidence)), 4),
                        bbox=r_ln.bbox,
                    )
                )
                engines_used.add("trocr_handwritten")
                handwriting_flagged = True
            else:
                merged_lines.append(r_ln)
                engines_used.add("rapidocr")

        offset = len(uncertain_rapid)
        for j, (c_ln, _) in enumerate(craft_candidates):
            hw_text = hw_texts[offset + j] if (offset + j) < len(hw_texts) else ""
            if hw_text:
                merged_lines.append(OcrLine(text=hw_text, confidence=0.68, bbox=c_ln.bbox))
                engines_used.add("trocr_handwritten")
                handwriting_flagged = True

        # 4. Fallback to Tesseract if available and no lines have been extracted yet
        if not merged_lines and self.tesseract.is_available():
            tess_res = self.tesseract.recognize(image_rgb)
            if tess_res.text:
                merged_lines.append(
                    OcrLine(
                        text=tess_res.text,
                        confidence=tess_res.average_confidence or 0.65,
                        bbox=None,
                    )
                )
                engines_used.add("tesseract")

        # Sort lines top-to-bottom, left-to-right for natural reading order
        merged_lines.sort(
            key=lambda ln: (_bbox_rect(ln.bbox)[1], _bbox_rect(ln.bbox)[0]) if ln.bbox else (0.0, 0.0)
        )

        if not merged_lines:
            warnings.append("No readable text detected by OCR/handwriting engines.")
            return OcrResult(
                engine="+".join(sorted(engines_used)) or "none",
                text="",
                lines=[],
                average_confidence=0.0,
                needs_review=True,
                warnings=warnings,
            )

        confs = [ln.confidence for ln in merged_lines]
        avg_conf: Optional[float] = round(sum(confs) / len(confs), 4) if confs else None
        low_conf_count = sum(1 for c in confs if c < 0.70)
        needs_review = handwriting_flagged or (avg_conf is not None and avg_conf < 0.70) or low_conf_count > 0

        if handwriting_flagged:
            warnings.append("Handwritten or cursive regions detected; manual review recommended.")
        if low_conf_count > 0:
            warnings.append(f"{low_conf_count} OCR line(s) below 70% confidence; manual review recommended.")

        return OcrResult(
            engine="+".join(sorted(engines_used)),
            text="\n".join(ln.text for ln in merged_lines),
            lines=merged_lines,
            average_confidence=avg_conf,
            needs_review=needs_review,
            warnings=warnings,
        )
