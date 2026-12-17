from difflib import SequenceMatcher
from typing import List, Optional, Tuple
import cv2
import numpy as np


def _detect_ink_bands(
    image_rgb: np.ndarray, x0: float, y0: float, x1: float, y1: float
) -> List[Tuple[float, float, float, float]]:
    """
    Detect distinct horizontal text/ink line bands inside [x0:x1, y0:y1] on image_rgb.
    Returns list of (band_x0, band_y0, band_x1, band_y1) in full-image pixel coordinates.
    """
    h, w = image_rgb.shape[:2]
    ix0 = max(0, min(w - 1, int(round(x0))))
    iy0 = max(0, min(h - 1, int(round(y0))))
    ix1 = max(ix0 + 1, min(w, int(round(x1))))
    iy1 = max(iy0 + 1, min(h, int(round(y1))))

    crop = image_rgb[iy0:iy1, ix0:ix1]
    if crop.size == 0 or crop.shape[0] < 4 or crop.shape[1] < 4:
        return []

    gray = cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
    # Adaptive threshold picks up handwriting ink cleanly under uneven phone lighting
    inv = cv2.adaptiveThreshold(
        gray,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY_INV,
        25,
        12,
    )
    row_counts = np.sum(inv > 0, axis=1)
    min_row_pixels = max(2, int(0.004 * crop.shape[1]))
    active = row_counts >= min_row_pixels

    raw_bands: List[Tuple[int, int]] = []
    in_band = False
    start_r = 0
    gap_tol = 4
    last_active = -1
    for r, is_on in enumerate(active):
        if is_on:
            if not in_band:
                in_band = True
                start_r = r
            last_active = r
        elif in_band and (r - last_active) > gap_tol:
            if (last_active - start_r) >= 4:
                raw_bands.append((start_r, last_active + 1))
            in_band = False
    if in_band and (last_active - start_r) >= 4:
        raw_bands.append((start_r, last_active + 1))

    bands: List[Tuple[float, float, float, float]] = []
    for r0, r1 in raw_bands:
        band_slice = inv[r0:r1, :]
        col_sums = np.sum(band_slice > 0, axis=0)
        nz_cols = np.where(col_sums > 0)[0]
        if len(nz_cols) == 0:
            continue
        bx0 = float(ix0 + max(0, int(nz_cols[0]) - 2))
        bx1 = float(ix0 + min(crop.shape[1], int(nz_cols[-1]) + 3))
        by0 = float(iy0 + max(0, r0 - 2))
        by1 = float(iy0 + min(crop.shape[0], r1 + 2))
        if bx1 > bx0 and by1 > by0:
            bands.append((bx0, by0, bx1, by1))

    return bands


def _rect_polygon(x0: float, y0: float, x1: float, y1: float) -> List[List[float]]:
    return [
        [round(x0, 2), round(y0, 2)],
        [round(x1, 2), round(y0, 2)],
        [round(x1, 2), round(y1, 2)],
        [round(x0, 2), round(y1, 2)],
    ]


def split_multiline_blocks_to_lines(
    image_rgb: Optional[np.ndarray],
    ocr_lines: List[dict],
) -> List[dict]:
    """
    When an OCR provider (such as Sarvam paragraph blocks) packs multiple \\n-separated lines
    into a single large bounding box, split it into per-line entries aligned to actual ink
    rows on image_rgb (or tight vertical slices when image pixels are unavailable).
    """
    expanded: List[dict] = []
    for ln in ocr_lines:
        raw_text = str(ln.get("text", ""))
        bbox = ln.get("bbox")
        conf = ln.get("confidence")
        sub_lines = [s.strip() for s in raw_text.splitlines() if s.strip()]

        if len(sub_lines) <= 1 or not bbox:
            expanded.append(ln)
            continue

        xs = [float(pt[0]) for pt in bbox]
        ys = [float(pt[1]) for pt in bbox]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)

        bands = (
            _detect_ink_bands(image_rgb, min_x, min_y, max_x, max_y)
            if image_rgb is not None
            else []
        )

        if len(bands) == len(sub_lines):
            for text_line, (bx0, by0, bx1, by1) in zip(sub_lines, bands):
                expanded.append(
                    {
                        "text": text_line,
                        "confidence": conf,
                        "bbox": _rect_polygon(bx0, by0, bx1, by1),
                    }
                )
        elif bands:
            # Constrain vertical range to actual ink span instead of dead white page margins
            ink_top = min(b[1] for b in bands)
            ink_bottom = max(b[3] for b in bands)
            ink_left = min(b[0] for b in bands)
            ink_right = max(b[2] for b in bands)
            n = len(sub_lines)
            span_h = max(1.0, ink_bottom - ink_top)
            for idx, text_line in enumerate(sub_lines):
                ry0 = ink_top + (idx / n) * span_h
                ry1 = ink_top + ((idx + 1) / n) * span_h
                expanded.append(
                    {
                        "text": text_line,
                        "confidence": conf,
                        "bbox": _rect_polygon(ink_left, ry0, ink_right, ry1),
                    }
                )
        else:
            n = len(sub_lines)
            span_h = max(1.0, max_y - min_y)
            for idx, text_line in enumerate(sub_lines):
                ry0 = min_y + (idx / n) * span_h
                ry1 = min_y + ((idx + 1) / n) * span_h
                expanded.append(
                    {
                        "text": text_line,
                        "confidence": conf,
                        "bbox": _rect_polygon(min_x, ry0, max_x, ry1),
                    }
                )

    return expanded


def remap_corrected_ocr_lines(
    original_lines: List[dict],
    new_text: str,
) -> Tuple[List[dict], bool]:
    """
    Map user-corrected OCR text lines back onto existing visual bounding boxes.
    Never fabricates new coordinates: lines that cannot be matched to a prior visual box
    receive bbox=None and trigger has_unmapped=True so users are warned rather than misled.
    """
    new_lines = [s.strip() for s in new_text.splitlines() if s.strip()]
    if not original_lines:
        return (
            [{"text": s, "confidence": None, "bbox": None} for s in new_lines],
            bool(new_lines),
        )

    # First flatten any remaining multi-line original blocks without image pixels just in case
    flat_orig = split_multiline_blocks_to_lines(None, original_lines)
    used_indices: set[int] = set()
    remapped: List[dict] = []
    has_unmapped = False

    same_count = len(new_lines) == len(flat_orig)

    for idx, line_txt in enumerate(new_lines):
        # 1. Positional alignment when line count matches and text has high overlap or small edit
        if same_count and idx not in used_indices:
            orig_item = flat_orig[idx]
            ratio = SequenceMatcher(None, line_txt.lower(), str(orig_item.get("text", "")).lower()).ratio()
            # Accept line-order alignment on single-line-count edits or shared field label prefix
            orig_prefix = str(orig_item.get("text", "")).split(":", 1)[0].strip().lower()
            new_prefix = line_txt.split(":", 1)[0].strip().lower()
            if ratio >= 0.30 or (orig_prefix and orig_prefix == new_prefix):
                used_indices.add(idx)
                remapped.append(
                    {
                        "text": line_txt,
                        "confidence": orig_item.get("confidence"),
                        "bbox": orig_item.get("bbox"),
                    }
                )
                if orig_item.get("bbox") is None:
                    has_unmapped = True
                continue

        # 2. Best similarity match across remaining original lines
        best_idx = -1
        best_score = 0.0
        for oi, orig_item in enumerate(flat_orig):
            if oi in used_indices:
                continue
            orig_txt = str(orig_item.get("text", ""))
            score = SequenceMatcher(None, line_txt.lower(), orig_txt.lower()).ratio()
            if score > best_score:
                best_score = score
                best_idx = oi

        if best_idx != -1 and best_score >= 0.45:
            used_indices.add(best_idx)
            orig_item = flat_orig[best_idx]
            remapped.append(
                {
                    "text": line_txt,
                    "confidence": orig_item.get("confidence"),
                    "bbox": orig_item.get("bbox"),
                }
            )
            if orig_item.get("bbox") is None:
                has_unmapped = True
        else:
            has_unmapped = True
            remapped.append({"text": line_txt, "confidence": None, "bbox": None})

    return remapped, has_unmapped
