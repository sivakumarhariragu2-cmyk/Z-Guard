from dataclasses import dataclass
import io
import logging
from pathlib import Path
import re
from typing import Iterable, List, Optional
import unicodedata
import uuid
import zipfile
import cv2
from docx import Document as DocxDocument
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps
import pymupdf

from app.core.security import build_safe_storage_path
from app.models.document import DetectionRecord
from app.services.ocr.router import OcrRouter

logger = logging.getLogger("zguard.redactor")


class RedactionError(ValueError):
    """Raised when permanent redaction cannot be safely performed."""


@dataclass
class UniversalRedactionResult:
    output_path: Path
    output_filename: str
    output_mime_type: str
    redacted_regions_count: int
    pages_redacted: List[int]
    metadata_stripped: bool


def _target_value(det: DetectionRecord) -> str:
    """Use edited_replacement if it looks like an edited sensitive value, else raw_value."""
    if det.status == "edited" and det.edited_replacement:
        # If user replaced with a masking token like [REDACTED], still redact raw_value
        if det.edited_replacement.startswith("[") and det.edited_replacement.endswith("]"):
            return det.raw_value
        return det.edited_replacement
    return det.raw_value


def _custom_replacement_text(det: DetectionRecord) -> Optional[str]:
    """
    Return the operator-provided replacement text when a detection was edited
    to a new value different from the original raw sensitive text.
    """
    if det.status != "edited" or not det.edited_replacement:
        return None
    rep = det.edited_replacement.strip()
    if not rep:
        return None
    if det.raw_value and rep.lower() == det.raw_value.strip().lower():
        return None
    return rep


def _find_unicode_font_path(needs_tamil: bool = True) -> Optional[Path]:
    if needs_tamil:
        font_candidates = [
            Path("C:/Windows/Fonts/Nirmala.ttc"),
            Path("C:/Windows/Fonts/Nirmala.ttf"),
            Path("/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        ]
    else:
        font_candidates = [
            Path("C:/Windows/Fonts/Nirmala.ttc"),
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        ]
    for cand in font_candidates:
        if cand.exists():
            return cand
    return None


def _candidate_targets(det: DetectionRecord) -> List[str]:
    """
    Return ordered search targets to locate and remove from the source document.
    Always prioritize raw_value (what actually exists in the uploaded file),
    falling back to edited_replacement only when raw_value is unavailable.
    """
    out: List[str] = []
    if det.raw_value:
        out.append(det.raw_value)
    if det.status == "edited" and det.edited_replacement:
        rep = det.edited_replacement.strip()
        if rep and not (rep.startswith("[") and rep.endswith("]")) and rep not in out:
            out.append(rep)
    return out


def _mask_token(det: DetectionRecord) -> str:
    custom = _custom_replacement_text(det)
    if custom is not None:
        return custom
    return f"[REDACTED_{det.category.upper()}]"


def _segment_text_by_font(
    text: str,
    primary_font: pymupdf.Font,
    primary_name: str,
    fallback_font: pymupdf.Font,
    fallback_name: str,
) -> List[tuple[str, pymupdf.Font, str]]:
    """Split text into contiguous runs so missing ASCII/Latin glyphs never drop from the PDF text layer."""
    if not text:
        return []
    runs: List[tuple[str, pymupdf.Font, str]] = []
    cur_buf: List[str] = []
    cur_use_primary: Optional[bool] = None

    for ch in text:
        use_primary = (ord(ch) > 127) and bool(primary_font.has_glyph(ord(ch)))
        if cur_use_primary is None or use_primary == cur_use_primary:
            cur_buf.append(ch)
            cur_use_primary = use_primary
        else:
            seg = "".join(cur_buf)
            runs.append((seg, primary_font if cur_use_primary else fallback_font, primary_name if cur_use_primary else fallback_name))
            cur_buf = [ch]
            cur_use_primary = use_primary

    if cur_buf and cur_use_primary is not None:
        seg = "".join(cur_buf)
        runs.append((seg, primary_font if cur_use_primary else fallback_font, primary_name if cur_use_primary else fallback_name))
    return runs


def _draw_pdf_replacements(
    page: pymupdf.Page,
    replacement_draws: List[tuple[pymupdf.Rect, str]],
) -> None:
    if not replacement_draws:
        return

    helv_font = pymupdf.Font("helv")
    has_non_ascii = any(any(ord(ch) > 127 for ch in rep) for _, rep in replacement_draws)
    uni_font = helv_font
    uni_name = "helv"

    if has_non_ascii:
        needs_tamil = any(any(0x0B80 <= ord(ch) <= 0x0BFF for ch in rep) for _, rep in replacement_draws)
        font_path = _find_unicode_font_path(needs_tamil=needs_tamil)
        if font_path is not None:
            try:
                uni_font = pymupdf.Font(fontfile=str(font_path))
                uni_name = "zguard_uni"
                page.insert_font(fontname=uni_name, fontfile=str(font_path))
            except Exception:
                uni_font = helv_font
                uni_name = "helv"

    page_w = float(page.rect.width)
    prepared: List[tuple[pymupdf.Rect, List[tuple[str, pymupdf.Font, str]], float, float]] = []

    # 1. Compute bounding boxes & draw all white backgrounds first so adjacent edits never cover prior text
    for rect, rep_text in replacement_draws:
        runs = _segment_text_by_font(rep_text, uni_font, uni_name, helv_font, "helv")
        box_w = max(12.0, float(rect.width))
        box_h = max(8.0, float(rect.height))
        fontsize = max(6.5, min(13.0, box_h * 0.78))
        text_w = sum(fobj.text_length(seg, fontsize=fontsize) for seg, fobj, _ in runs)
        if text_w > box_w - 2.0 and box_w > 16.0:
            scaled = fontsize * ((box_w - 2.0) / max(text_w, 1.0))
            fontsize = max(6.0, scaled)
            text_w = sum(fobj.text_length(seg, fontsize=fontsize) for seg, fobj, _ in runs)

        bg_x1 = min(page_w - 4.0, max(float(rect.x1), float(rect.x0) + text_w + 4.0))
        bg_rect = pymupdf.Rect(float(rect.x0), float(rect.y0), bg_x1, float(rect.y1))
        page.draw_rect(bg_rect, color=None, fill=(1, 1, 1))
        baseline_y = min(float(rect.y1) - 1.0, float(rect.y0) + (box_h + fontsize * 0.72) / 2.0)
        prepared.append((rect, runs, fontsize, baseline_y))

    # 2. Insert visible replacement text in the PDF text layer
    for rect, runs, fontsize, baseline_y in prepared:
        cursor_x = float(rect.x0) + 1.5
        for seg, fobj, fname in runs:
            page.insert_text(
                pymupdf.Point(cursor_x, baseline_y),
                seg,
                fontname=fname,
                fontsize=fontsize,
                color=(0.05, 0.05, 0.05),
            )
            cursor_x += fobj.text_length(seg, fontsize=fontsize)


def _norm_alnum(s: str) -> str:
    """Normalize text for OCR/Unicode matching while preserving Tamil and Latin letters/digits."""
    normalized = unicodedata.normalize("NFKC", s or "")
    return re.sub(r"[^\w\u0B80-\u0BFF]", "", normalized, flags=re.UNICODE).replace("_", "").lower()


def _parse_manual_bbox(det: DetectionRecord) -> Optional[List[float]]:
    raw = getattr(det, "manual_bbox_json", None)
    if not raw:
        return None
    try:
        import json

        coords = json.loads(raw)
        if isinstance(coords, list) and len(coords) == 4:
            vals = [float(v) for v in coords]
            if vals[2] > vals[0] and vals[3] > vals[1] and vals[0] >= 0 and vals[1] >= 0:
                return vals
    except Exception:
        return None
    return None


def _scale_manual_bbox(coords: List[float], width: float, height: float) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = coords
    if max(coords) <= 1.0001:
        return (
            max(0.0, x0 * width),
            max(0.0, y0 * height),
            min(width, x1 * width),
            min(height, y1 * height),
        )
    return (
        max(0.0, x0),
        max(0.0, y0),
        min(width, x1),
        min(height, y1),
    )


def _char_visual_width(ch: str) -> float:
    if ch in "iIl1!.,:; '|/\\[]()":
        return 0.52
    if ch in "MWmw@%#&":
        return 1.30
    if ch.isdigit() or ch.isupper():
        return 1.12
    return 0.95


def _weighted_x_span(
    text: str, idx: int, target_len: int, min_x: float, total_w: float, max_w_ref: Optional[float] = None
) -> tuple[float, float]:
    weights = [_char_visual_width(c) for c in text]
    denom = max_w_ref if (max_w_ref and max_w_ref > 0) else max(sum(weights), 1e-6)
    prefix_w = sum(weights[:idx])
    target_w = sum(weights[idx : idx + target_len])
    # Conservative left safety margin prevents clipping leading glyph in proportional fonts/handwriting
    margin = max(6.0, 0.045 * total_w) if idx > 0 else 0.0
    sub_x0 = max(min_x, min_x + (prefix_w / denom) * total_w - margin)
    sub_x1 = min(min_x + total_w, min_x + ((prefix_w + target_w) / denom) * total_w + 4.0)
    return sub_x0, sub_x1


def _ocr_sub_rect(bbox: list, line_text: str, target: str) -> tuple[float, float, float, float]:
    """
    Compute a targeted sub-rectangle within an OCR block bbox when target is a
    substring of line_text (handling both single-line and multi-line Sarvam blocks),
    preventing adjacent rejected lines/text from being blacked out while avoiding
    left-edge proportional font clipping.
    """
    xs = [float(pt[0]) for pt in bbox]
    ys = [float(pt[1]) for pt in bbox]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    total_w = max_x - min_x

    sub_lines = line_text.splitlines()
    if len(sub_lines) > 1:
        n_rows = len(sub_lines)
        total_h = max_y - min_y
        max_w_ref = max((sum(_char_visual_width(c) for c in ln) for ln in sub_lines), default=1.0)
        t_norm = _norm_alnum(target)
        for row_idx, row_str in enumerate(sub_lines):
            if target in row_str or (t_norm and t_norm in _norm_alnum(row_str)):
                row_y0 = min_y + (row_idx / n_rows) * total_h
                row_y1 = min_y + ((row_idx + 1) / n_rows) * total_h
                c_idx = row_str.find(target)
                if c_idx != -1 and max_w_ref > 0:
                    sub_x0, sub_x1 = _weighted_x_span(
                        row_str, c_idx, len(target), min_x, total_w, max_w_ref=max_w_ref
                    )
                    return sub_x0, row_y0, sub_x1, row_y1
                return min_x, row_y0, max_x, row_y1

    idx = line_text.find(target)
    if idx != -1 and len(line_text) > 0:
        sub_x0, sub_x1 = _weighted_x_span(line_text, idx, len(target), min_x, total_w)
        return sub_x0, min_y, sub_x1, max_y
    return min_x, min_y, max_x, max_y


def _redact_pdf(
    source_path: Path,
    storage_root: Path,
    document_id: str,
    approved_dets: List[DetectionRecord],
    extraction_pages: List[dict],
    strip_metadata: bool,
) -> UniversalRedactionResult:
    output_id = f"redacted_{document_id}_{uuid.uuid4().hex[:8]}"
    output_path = build_safe_storage_path(storage_root, output_id, "pdf")

    try:
        doc = pymupdf.open(str(source_path))
    except Exception as exc:
        raise RedactionError(f"Failed to open source PDF for redaction: {exc}") from exc

    page_ext_map = {int(p.get("page_number", 1)): p for p in extraction_pages}
    total_regions = 0
    pages_modified: set[int] = set()
    unmatched_dets: List[str] = []

    try:
        dets_by_page: dict[int, list[DetectionRecord]] = {}
        for det in approved_dets:
            dets_by_page.setdefault(det.page_number, []).append(det)

        for page_num, page_dets in dets_by_page.items():
            page_idx = page_num - 1
            if page_idx < 0 or page_idx >= doc.page_count:
                for det in page_dets:
                    unmatched_dets.append(f"{det.category} (Page {page_num} missing)")
                continue
            page = doc.load_page(page_idx)
            page_had_redactions = False
            ext_page = page_ext_map.get(page_num, {})
            ocr_lines = ext_page.get("ocr_lines", [])
            ocr_dpi = int(ext_page.get("ocr_dpi", 200) or 200)
            scale = 72.0 / float(ocr_dpi)

            replacement_draws: List[tuple[pymupdf.Rect, str]] = []

            for det in page_dets:
                det_regions = 0
                custom_rep = _custom_replacement_text(det)
                fill_color = (1, 1, 1) if custom_rep is not None else (0, 0, 0)

                manual_coords = _parse_manual_bbox(det)
                if manual_coords is not None:
                    mx0, my0, mx1, my1 = _scale_manual_bbox(
                        manual_coords, float(page.rect.width), float(page.rect.height)
                    )
                    m_rect = pymupdf.Rect(mx0, my0, mx1, my1)
                    page.add_redact_annot(m_rect, fill=fill_color)
                    if custom_rep is not None:
                        replacement_draws.append((m_rect, custom_rep))
                    total_regions += 1
                    det_regions += 1
                    page_had_redactions = True

                for target in _candidate_targets(det):
                    # 1. Try digital PDF text search first
                    quads = page.search_for(target, quads=True)
                    if quads:
                        prev_rect: Optional[pymupdf.Rect] = None
                        for quad in quads:
                            page.add_redact_annot(quad, fill=fill_color)
                            if custom_rep is not None:
                                q_rect = quad.rect if hasattr(quad, "rect") else pymupdf.Rect(quad)
                                is_wrapped_cont = (
                                    prev_rect is not None
                                    and abs(q_rect.y0 - prev_rect.y1) < 5.0
                                    and prev_rect.x0 > q_rect.x0
                                )
                                if not is_wrapped_cont:
                                    replacement_draws.append((q_rect, custom_rep))
                                prev_rect = q_rect
                            total_regions += 1
                            det_regions += 1
                            page_had_redactions = True
                        break

                    # 2. Scanned PDF fallback: map OCR line bounding boxes to PDF points
                    target_norm = _norm_alnum(target)
                    for line in ocr_lines:
                        line_text = str(line.get("text", ""))
                        bbox = line.get("bbox")
                        if not bbox:
                            continue
                        if target in line_text or (target_norm and target_norm in _norm_alnum(line_text)):
                            sx0, sy0, sx1, sy1 = _ocr_sub_rect(bbox, line_text, target)
                            rect = pymupdf.Rect(
                                sx0 * scale,
                                sy0 * scale,
                                sx1 * scale,
                                sy1 * scale,
                            )
                            page.add_redact_annot(rect, fill=fill_color)
                            if custom_rep is not None:
                                replacement_draws.append((rect, custom_rep))
                            total_regions += 1
                            det_regions += 1
                            page_had_redactions = True
                    if det_regions > 0:
                        break

                if det_regions == 0:
                    unmatched_dets.append(f"{det.label} (Page {page_num}) [{det.id}]")

            if page_had_redactions:
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
                _draw_pdf_replacements(page, replacement_draws)
                pages_modified.add(page_num)

        if unmatched_dets or total_regions == 0:
            detail = ", ".join(unmatched_dets) if unmatched_dets else "all approved detections"
            raise RedactionError(
                f"Could not locate PDF/OCR regions for required redaction(s): {detail}."
            )

        # Remove all embedded files / attachments
        for emb_name in list(doc.embfile_names()):
            doc.embfile_del(emb_name)

        if strip_metadata:
            doc.set_metadata({})
            try:
                doc.del_xml_metadata()
            except Exception:
                pass

        doc.save(str(output_path), garbage=4, deflate=True)
    finally:
        doc.close()

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RedactionError("Redacted PDF artifact failed to write cleanly.")

    return UniversalRedactionResult(
        output_path=output_path,
        output_filename=output_path.name,
        output_mime_type="application/pdf",
        redacted_regions_count=total_regions,
        pages_redacted=sorted(pages_modified),
        metadata_stripped=strip_metadata,
    )


_DOCX_INVISIBLE_CHARS = {"\u200b", "\u200c", "\u200d", "\ufeff", "\u00ad"}
_DOCX_PUNCT_TRANSLATION = {
    "\u2010": "-",
    "\u2011": "-",
    "\u2012": "-",
    "\u2013": "-",
    "\u2014": "-",
    "\u2015": "-",
    "\u2212": "-",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
}


def _paragraph_text_segments(paragraph) -> list[tuple[object, str, str]]:
    """
    Return ordered XML text-producing segments inside a paragraph:
    - <w:t> elements (actual text runs, hyperlinks, SDTs)
    - <w:br>/<w:cr> elements represented as '\\n'
    - <w:tab> elements represented as '\\t'
    This ensures offset alignment matches python-docx's paragraph.text extraction.
    """
    elems = paragraph._element.xpath(
        ".//*[local-name()='t' or local-name()='br' or local-name()='cr' or local-name()='tab']"
    )
    segments: list[tuple[object, str, str]] = []
    for el in elems:
        tag = el.tag.rsplit("}", 1)[-1]
        if tag == "t":
            segments.append((el, "t", el.text or ""))
        elif tag in {"br", "cr"}:
            segments.append((el, "br", "\n"))
        elif tag == "tab":
            segments.append((el, "tab", "\t"))
    return segments


def _normalize_with_map(raw: str) -> tuple[str, list[int], list[int]]:
    """
    Apply Unicode NFKC normalization, smart-quote/dash normalization, invisible-char
    stripping, and whitespace collapsing while tracking exact original character bounds.
    """
    norm_chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch in _DOCX_INVISIBLE_CHARS:
            i += 1
            continue
        if ch.isspace() or ch == "\u00a0":
            j = i + 1
            while j < n and (
                raw[j].isspace() or raw[j] == "\u00a0" or raw[j] in _DOCX_INVISIBLE_CHARS
            ):
                j += 1
            if norm_chars:
                norm_chars.append(" ")
                starts.append(i)
                ends.append(j)
            i = j
        else:
            mapped = unicodedata.normalize("NFKC", ch)
            for mch in mapped:
                mch = _DOCX_PUNCT_TRANSLATION.get(mch, mch)
                if mch in _DOCX_INVISIBLE_CHARS:
                    continue
                if mch.isspace() or mch == "\u00a0":
                    if norm_chars and norm_chars[-1] != " ":
                        norm_chars.append(" ")
                        starts.append(i)
                        ends.append(i + 1)
                else:
                    norm_chars.append(mch)
                    starts.append(i)
                    ends.append(i + 1)
            i += 1
    while norm_chars and norm_chars[-1] == " ":
        norm_chars.pop()
        starts.pop()
        ends.pop()
    return "".join(norm_chars), starts, ends


def _normalize_target_for_match(target: str) -> str:
    norm_str, _, _ = _normalize_with_map(target)
    return norm_str


def _apply_span_replacement(segments: list[tuple[object, str, str]], idx: int, end_idx: int, replacement: str) -> None:
    cursor = 0
    replaced_started = False
    for el, kind, txt in segments:
        r_len = len(txt)
        r_start = cursor
        r_end = cursor + r_len
        cursor = r_end

        if r_end <= idx or r_start >= end_idx:
            continue

        local_start = max(0, idx - r_start)
        local_end = min(r_len, end_idx - r_start)
        if kind == "t":
            new_txt = txt[:local_start] + (replacement if not replaced_started else "") + txt[local_end:]
            el.text = new_txt
            if new_txt and (new_txt[0].isspace() or new_txt[-1].isspace()):
                el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            replaced_started = True
        else:
            # Remove covered <w:br/> / <w:cr/> / <w:tab/> elements inside the redacted span
            parent = el.getparent()
            if not replaced_started and replacement:
                # Replace leading break/tab in-place with a <w:t> node so replacement isn't lost
                t_tag = el.tag.rsplit("}", 1)[0] + "}t" if "}" in el.tag else "t"
                from lxml import etree

                t_el = etree.Element(t_tag)
                t_el.text = replacement
                if replacement[0].isspace() or replacement[-1].isspace():
                    t_el.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                if parent is not None:
                    parent.replace(el, t_el)
                replaced_started = True
            elif parent is not None:
                parent.remove(el)


def _find_normalized_span(full_text: str, target: str) -> tuple[int, int] | None:
    idx = full_text.find(target)
    if idx != -1:
        return idx, idx + len(target)

    norm_target = _normalize_target_for_match(target)
    if not norm_target:
        return None
    norm_full, starts, ends = _normalize_with_map(full_text)
    n_idx = norm_full.find(norm_target)
    if n_idx == -1 and len(norm_target) >= 8:
        # Case-insensitive fallback if capitalization drifted cleanly across equal-length BMP chars
        norm_full_low = "".join(c.lower() for c in norm_full)
        norm_target_low = "".join(c.lower() for c in norm_target)
        if len(norm_full_low) == len(norm_full) and len(norm_target_low) == len(norm_target):
            n_idx = norm_full_low.find(norm_target_low)
    if n_idx == -1:
        return None
    return starts[n_idx], ends[n_idx + len(norm_target) - 1]


def _replace_in_paragraph_runs(paragraph, target: str, replacement: str) -> int:
    """
    Replace target across possibly-split Word runs (<w:r>), <w:br/>, <w:tab/>, or XML <w:t> nodes
    while preserving run formatting and structure outside the matched span.
    """
    if not target:
        return 0
    count = 0
    while True:
        segments = _paragraph_text_segments(paragraph)
        if not segments:
            break
        full_text = "".join(txt for _, _, txt in segments)
        span = _find_normalized_span(full_text, target)
        if span is None:
            break
        _apply_span_replacement(segments, span[0], span[1], replacement)
        count += 1
    return count


def _replace_across_paragraphs(paragraphs: list, target: str, replacement: str) -> int:
    """
    Match target spanning consecutive paragraphs (e.g., multi-line address split across
    table cell paragraphs or body paragraphs) using Unicode & whitespace normalized mapping.
    """
    norm_target = _normalize_target_for_match(target)
    if not norm_target or len(paragraphs) < 2:
        return 0
    count = 0
    while True:
        p_texts: list[str] = []
        p_segments: list[list[tuple[object, str, str]]] = []
        for p in paragraphs:
            segs = _paragraph_text_segments(p)
            p_segments.append(segs)
            p_texts.append("".join(txt for _, _, txt in segs))

        # Join non-empty paragraphs with single spaces while tracking character offsets per paragraph
        combined_parts: list[str] = []
        para_spans: list[tuple[int, int, int]] = []  # (p_idx, comb_start, comb_end)
        cur = 0
        for p_idx, raw in enumerate(p_texts):
            if not raw.strip():
                continue
            if combined_parts:
                combined_parts.append(" ")
                cur += 1
            para_spans.append((p_idx, cur, cur + len(raw)))
            combined_parts.append(raw)
            cur += len(raw)

        combined = "".join(combined_parts)
        span = _find_normalized_span(combined, target)
        if span is None:
            break
        c_start, c_end = span

        first_placed = False
        for p_idx, p_start, p_end in para_spans:
            if p_end <= c_start or p_start >= c_end:
                continue
            local_start = max(0, c_start - p_start)
            local_end = min(p_end - p_start, c_end - p_start)
            rep_here = replacement if not first_placed else ""
            _apply_span_replacement(p_segments[p_idx], local_start, local_end, rep_here)
            first_placed = True
        if not first_placed:
            break
        count += 1
    return count


def _iter_table_paragraph_groups(table):
    for row in table.rows:
        for cell in row.cells:
            if cell.paragraphs:
                yield list(cell.paragraphs)
            for nested in cell.tables:
                yield from _iter_table_paragraph_groups(nested)


_PURE_FIELD_LABEL_RE = re.compile(
    r"^(?:permanent|present|current|office|branch|residential|mailing|home|shipping|billing)?\s*"
    r"(?:address|addr|location|pin|pincode|email|phone|mobile|passport|aadhaar|pan|ifsc|name)\s*:?$",
    re.IGNORECASE,
)


def _docx_target_variants(det: DetectionRecord) -> list[str]:
    """Build ordered target strings, including pipe-separated value segments for legacy table detections."""
    variants: list[str] = []
    for base in _candidate_targets(det):
        if base and base not in variants:
            variants.append(base)
        if base and "|" in base:
            segs = [s.strip() for s in base.split("|") if s.strip()]
            value_segs = [s for s in segs if not _PURE_FIELD_LABEL_RE.fullmatch(s)]
            cand_segs = value_segs or segs
            # Prefer segments containing digits/PIN or longest content
            cand_segs.sort(key=lambda s: (bool(re.search(r"\b[1-9]\d{5}\b", s)), len(s)), reverse=True)
            for seg in cand_segs:
                if len(seg) >= 6 and seg not in variants:
                    variants.append(seg)
    return variants


def _iter_table_paragraphs(table):
    for row in table.rows:
        for cell in row.cells:
            for p in cell.paragraphs:
                yield p
            for nested in cell.tables:
                yield from _iter_table_paragraphs(nested)


def _iter_all_docx_paragraphs(doc: DocxDocument):
    for p in doc.paragraphs:
        yield p
    for t in doc.tables:
        yield from _iter_table_paragraphs(t)
    for section in doc.sections:
        for hf in (
            section.header,
            section.first_page_header,
            section.even_page_header,
            section.footer,
            section.first_page_footer,
            section.even_page_footer,
        ):
            if hf is not None:
                for p in hf.paragraphs:
                    yield p
                for t in hf.tables:
                    yield from _iter_table_paragraphs(t)


def _redact_docx(
    source_path: Path,
    storage_root: Path,
    document_id: str,
    approved_dets: List[DetectionRecord],
    strip_metadata: bool,
) -> UniversalRedactionResult:
    output_id = f"redacted_{document_id}_{uuid.uuid4().hex[:8]}"
    output_path = build_safe_storage_path(storage_root, output_id, "docx")

    try:
        doc = DocxDocument(str(source_path))
    except Exception as exc:
        raise RedactionError(f"Failed to open DOCX file for redaction: {exc}") from exc

    total_replacements = 0
    matched_det_ids: set[str] = set()
    det_variants = {det.id: _docx_target_variants(det) for det in approved_dets}
    ordered_dets = sorted(
        approved_dets,
        key=lambda d: max((len(t) for t in det_variants.get(d.id, [])), default=0),
        reverse=True,
    )

    # Pass 1: Paragraph & run-level replacement (with normalized Unicode/whitespace + <w:br>/<w:tab>/<w:t>)
    for p in _iter_all_docx_paragraphs(doc):
        for det in ordered_dets:
            for target in det_variants.get(det.id, []):
                replaced = _replace_in_paragraph_runs(p, target, _mask_token(det))
                if replaced > 0:
                    total_replacements += replaced
                    matched_det_ids.add(det.id)
                    break

    # Pass 2: Multi-paragraph replacement across table cells and consecutive body paragraphs
    para_groups: list[list] = [list(doc.paragraphs)]
    for t in doc.tables:
        para_groups.extend(_iter_table_paragraph_groups(t))
    for section in doc.sections:
        for hf in (
            section.header,
            section.first_page_header,
            section.even_page_header,
            section.footer,
            section.first_page_footer,
            section.even_page_footer,
        ):
            if hf is not None:
                if hf.paragraphs:
                    para_groups.append(list(hf.paragraphs))
                for t in hf.tables:
                    para_groups.extend(_iter_table_paragraph_groups(t))

    for group in para_groups:
        if len(group) < 2:
            continue
        for det in ordered_dets:
            for target in det_variants.get(det.id, []):
                replaced = _replace_across_paragraphs(group, target, _mask_token(det))
                if replaced > 0:
                    total_replacements += replaced
                    matched_det_ids.add(det.id)
                    break

    if strip_metadata:
        cp = doc.core_properties
        cp.author = ""
        cp.title = ""
        cp.subject = ""
        cp.keywords = ""
        cp.comments = ""
        cp.last_modified_by = ""

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)

    # Second pass: sanitize raw XML (tracked deletions, comments, embedded objects)
    with zipfile.ZipFile(buf, "r") as zin, zipfile.ZipFile(
        output_path, "w", compression=zipfile.ZIP_DEFLATED
    ) as zout:
        for item in zin.infolist():
            # Strip embedded objects/attachments
            if item.filename.startswith("word/embeddings/"):
                continue
            data = zin.read(item.filename)
            if item.filename.endswith(".xml") and (
                item.filename.startswith("word/") or item.filename.startswith("docProps/")
            ):
                xml_text = data.decode("utf-8", errors="replace")
                for det in approved_dets:
                    for target in _candidate_targets(det):
                        if target and target in xml_text:
                            xml_text = xml_text.replace(target, _mask_token(det))
                            total_replacements += 1
                            matched_det_ids.add(det.id)
                            break
                data = xml_text.encode("utf-8")
            zout.writestr(item, data)

    unmatched_docx = [
        f"{det.label} ({det.location})" for det in approved_dets if det.id not in matched_det_ids
    ]
    if total_replacements == 0 or unmatched_docx:
        # Log structural diagnostics only; never emit raw sensitive values or page contents
        for det in approved_dets:
            if det.id not in matched_det_ids:
                logger.warning(
                    "DOCX redaction miss doc_id=%s det_id=%s category=%s label=%r raw_len=%d variant_lens=%s",
                    document_id,
                    det.id,
                    det.category,
                    det.label,
                    len(det.raw_value or ""),
                    [len(v) for v in det_variants.get(det.id, [])],
                )
        if output_path.exists():
            output_path.unlink()
        raise RedactionError(
            "Manual review required: could not locate matching text in the DOCX package for required redaction(s): "
            + (", ".join(unmatched_docx) or "all approved detections")
            + ". Edit or verify the detected text in the Human Review Queue before redacting."
        )

    return UniversalRedactionResult(
        output_path=output_path,
        output_filename=output_path.name,
        output_mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        redacted_regions_count=total_replacements,
        pages_redacted=[1],
        metadata_stripped=strip_metadata,
    )


def _redact_image(
    source_path: Path,
    storage_root: Path,
    document_id: str,
    extension: str,
    approved_dets: List[DetectionRecord],
    extraction_pages: List[dict],
    strip_metadata: bool,
) -> UniversalRedactionResult:
    ext = extension.lower().lstrip(".")
    output_id = f"redacted_{document_id}_{uuid.uuid4().hex[:8]}"
    output_path = build_safe_storage_path(storage_root, output_id, ext)

    try:
        with Image.open(source_path) as img:
            oriented = ImageOps.exif_transpose(img).convert("RGB")
            rgb = np.array(oriented)
    except Exception as exc:
        raise RedactionError(f"Failed to open image file for redaction: {exc}") from exc

    ocr_lines = extraction_pages[0].get("ocr_lines", []) if extraction_pages else []
    if not ocr_lines:
        ocr_res = OcrRouter().run_ocr(rgb)
        ocr_lines = [
            {"text": ln.text, "confidence": ln.confidence, "bbox": ln.bbox}
            for ln in ocr_res.lines
        ]

    regions_drawn = 0
    unmatched_image: List[str] = []
    img_h, img_w = float(rgb.shape[0]), float(rgb.shape[1])
    image_replacements: List[tuple[int, int, int, int, str, tuple[int, int, int], tuple[int, int, int]]] = []

    def _sample_bg(x0: int, y0: int, x1: int, y1: int) -> tuple[int, int, int]:
        h_max, w_max = rgb.shape[0], rgb.shape[1]
        samples = []
        if y0 >= 3:
            samples.append(rgb[max(0, y0 - 3):y0, x0:x1].reshape(-1, 3))
        if y1 + 3 <= h_max:
            samples.append(rgb[y1:min(h_max, y1 + 3), x0:x1].reshape(-1, 3))
        if x0 >= 3:
            samples.append(rgb[y0:y1, max(0, x0 - 3):x0].reshape(-1, 3))
        if x1 + 3 <= w_max:
            samples.append(rgb[y0:y1, x1:min(w_max, x1 + 3)].reshape(-1, 3))
        valid = [s for s in samples if s.size > 0]
        if not valid:
            return (255, 255, 255)
        med = np.median(np.vstack(valid), axis=0)
        return (int(med[0]), int(med[1]), int(med[2]))

    def _apply_region(x0: int, y0: int, x1: int, y1: int, custom_rep: Optional[str]) -> None:
        if custom_rep is None:
            cv2.rectangle(rgb, (x0, y0), (x1, y1), (0, 0, 0), thickness=-1)
        else:
            bg = _sample_bg(x0, y0, x1, y1)
            cv2.rectangle(rgb, (x0, y0), (x1, y1), bg, thickness=-1)
            lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
            ink = (245, 245, 245) if lum < 128 else (15, 15, 15)
            image_replacements.append((x0, y0, x1, y1, custom_rep, bg, ink))

    for det in approved_dets:
        det_drawn = 0
        custom_rep = _custom_replacement_text(det)
        manual_coords = _parse_manual_bbox(det)
        if manual_coords is not None:
            mx0, my0, mx1, my1 = _scale_manual_bbox(manual_coords, img_w, img_h)
            x0 = max(0, int(round(mx0)) - 2)
            y0 = max(0, int(round(my0)) - 2)
            x1 = min(rgb.shape[1], int(round(mx1)) + 2)
            y1 = min(rgb.shape[0], int(round(my1)) + 2)
            if x1 > x0 and y1 > y0:
                _apply_region(x0, y0, x1, y1, custom_rep)
                regions_drawn += 1
                det_drawn += 1

        for target in _candidate_targets(det):
            target_norm = _norm_alnum(target)
            for line in ocr_lines:
                line_text = str(line.get("text", ""))
                bbox = line.get("bbox")
                if not bbox:
                    continue
                if target in line_text or (target_norm and target_norm in _norm_alnum(line_text)):
                    sx0, sy0, sx1, sy1 = _ocr_sub_rect(bbox, line_text, target)
                    pad = 3
                    x0 = max(0, int(round(sx0)) - pad)
                    y0 = max(0, int(round(sy0)) - pad)
                    x1 = min(rgb.shape[1], int(round(sx1)) + pad)
                    y1 = min(rgb.shape[0], int(round(sy1)) + pad)
                    if x1 > x0 and y1 > y0:
                        _apply_region(x0, y0, x1, y1, custom_rep)
                        regions_drawn += 1
                        det_drawn += 1
            if det_drawn > 0:
                break

        if det_drawn == 0:
            unmatched_image.append(f"{det.label} [{det.id}]")

    if unmatched_image or regions_drawn == 0:
        raise RedactionError(
            "Could not map visual bounding boxes for required redaction(s): "
            + (", ".join(unmatched_image) if unmatched_image else "all approved detections")
            + ". Flagged for manual visual review."
        )

    clean_img = Image.fromarray(rgb)
    if image_replacements:
        draw = ImageDraw.Draw(clean_img)
        font_path = _find_unicode_font_path()
        for x0, y0, x1, y1, rep_text, bg_color, ink_color in image_replacements:
            box_w = max(20, x1 - x0)
            box_h = max(14, y1 - y0)
            font_size = max(11, min(42, int(box_h * 0.72)))
            font_obj = None
            while font_size >= 11:
                try:
                    font_obj = (
                        ImageFont.truetype(str(font_path), size=font_size)
                        if font_path is not None
                        else ImageFont.load_default()
                    )
                except Exception:
                    font_obj = ImageFont.load_default()
                    break
                tb = draw.textbbox((0, 0), rep_text, font=font_obj)
                tw = tb[2] - tb[0]
                if tw <= box_w - 4 or font_path is None:
                    break
                font_size -= 1
            tb = draw.textbbox((0, 0), rep_text, font=font_obj)
            tw = tb[2] - tb[0]
            th = tb[3] - tb[1]
            # Expand background fill if replacement text is wider than original box
            if x0 + tw + 6 > x1:
                ext_x1 = min(clean_img.width - 1, x0 + tw + 6)
                draw.rectangle([x0, y0, ext_x1, y1], fill=bg_color)
            text_y = y0 + max(0, (box_h - th) // 2) - tb[1]
            draw.text((x0 + 2, text_y), rep_text, font=font_obj, fill=ink_color)
    pil_format = "JPEG" if ext in {"jpg", "jpeg"} else "PNG"
    clean_img.save(str(output_path), format=pil_format)
    mime = "image/jpeg" if pil_format == "JPEG" else "image/png"

    return UniversalRedactionResult(
        output_path=output_path,
        output_filename=output_path.name,
        output_mime_type=mime,
        redacted_regions_count=regions_drawn,
        pages_redacted=[1],
        metadata_stripped=strip_metadata,
    )


def _redact_plain_text(
    source_path: Path,
    storage_root: Path,
    document_id: str,
    extension: str,
    approved_dets: List[DetectionRecord],
    strip_metadata: bool,
) -> UniversalRedactionResult:
    ext = extension.lower().lstrip(".")
    output_id = f"redacted_{document_id}_{uuid.uuid4().hex[:8]}"
    output_path = build_safe_storage_path(storage_root, output_id, ext)

    text = source_path.read_text(encoding="utf-8", errors="replace")
    count = 0
    unmatched_txt: List[str] = []
    for det in approved_dets:
        det_hits = 0
        for target in _candidate_targets(det):
            if target and target in text:
                occurrences = text.count(target)
                text = text.replace(target, _mask_token(det))
                count += occurrences
                det_hits += occurrences
                break
        if det_hits == 0:
            unmatched_txt.append(det.label)

    if count == 0 or unmatched_txt:
        raise RedactionError(
            "Could not locate approved detection(s) in text document: "
            + (", ".join(unmatched_txt) if unmatched_txt else "all")
        )

    output_path.write_text(text, encoding="utf-8")
    return UniversalRedactionResult(
        output_path=output_path,
        output_filename=output_path.name,
        output_mime_type="text/plain",
        redacted_regions_count=count,
        pages_redacted=[1],
        metadata_stripped=strip_metadata,
    )


_REDACTED_TOKEN_RE = re.compile(r"\[REDACTED(?:_[A-Z0-9_]+)?\]")


def _wrap_preserving_tokens(line: str, max_width: int = 74) -> list[str]:
    """Wrap line around whitespace without ever splitting bracketed [REDACTED_*] tokens."""
    if not line.strip():
        return [""]
    words = line.split(" ")
    out: list[str] = []
    cur = ""
    for w in words:
        cand = f"{cur} {w}".strip() if cur else w
        if len(cand) <= max_width or not cur:
            cur = cand
        else:
            out.append(cur)
            cur = w
    if cur:
        out.append(cur)
    return out or [""]


def render_translated_protected_pdf(
    translated_text: str,
    storage_root: Path,
    document_id: str,
    strip_metadata: bool = True,
    detections: Optional[Iterable[DetectionRecord]] = None,
) -> tuple[Path, str]:
    """
    Render masked & translated text into a genuine Unicode-compatible PDF
    using an embedded Tamil/Latin TTF font (Nirmala.ttc on Windows or fallback).
    Every sensitive/masked region receives a permanently embedded solid opaque black
    redaction rectangle spanning the complete sensitive text region width, with crisp
    white [REDACTED_*] label text and zero underlying original sensitive text.
    """
    output_id = f"redacted_translated_{document_id}_{uuid.uuid4().hex[:8]}"
    output_path = build_safe_storage_path(storage_root, output_id, "pdf")

    font_path = _find_unicode_font_path()
    font_obj = pymupdf.Font(fontfile=str(font_path)) if font_path is not None else pymupdf.Font("helv")

    det_list = [d for d in (detections or []) if d.status != "rejected"]
    # Map token -> (display_label, max raw character length)
    mask_display_map: dict[str, str] = {}
    token_raw_len: dict[str, int] = {}
    exact_tokens: list[str] = []
    for det in det_list:
        raw_len = len((det.raw_value or "").strip())
        cat_token = f"[REDACTED_{det.category.upper()}]"
        token_raw_len[cat_token] = max(token_raw_len.get(cat_token, 0), raw_len)
        token_raw_len["[REDACTED]"] = max(token_raw_len.get("[REDACTED]", 0), raw_len)
        if det.edited_replacement:
            rep = det.edited_replacement.strip()
            if rep and len(rep) >= 2 and not _REDACTED_TOKEN_RE.fullmatch(rep):
                mask_display_map[rep] = cat_token
                token_raw_len[rep] = max(token_raw_len.get(rep, 0), raw_len, len(rep))
                exact_tokens.append(rep)
        rv = (det.raw_value or "").strip()
        if rv and len(rv) >= 3:
            mask_display_map[rv] = cat_token
            token_raw_len[rv] = max(token_raw_len.get(rv, 0), raw_len)
            exact_tokens.append(rv)

    exact_tokens_sorted = sorted(set(exact_tokens), key=len, reverse=True)
    parts_regex_bits = [r"\[REDACTED(?:_[A-Z0-9_]+)?\]"] + [re.escape(t) for t in exact_tokens_sorted]
    token_split_re = re.compile("(" + "|".join(parts_regex_bits) + ")")

    pdf = pymupdf.open()
    try:
        margin_x = 48.0
        max_right_x = 547.0
        line_step = 20.0

        # Split into sections by --- Page N --- if present
        raw_sections = re.split(r"(?=^---\s*Page\s+\d+\s*---$)", translated_text, flags=re.MULTILINE)
        sections = [s.strip() for s in raw_sections if s.strip()] or [translated_text]

        for sec in sections:
            page = pdf.new_page(width=595, height=842)
            tw = pymupdf.TextWriter(page.rect)
            page_bars: list[tuple[pymupdf.Rect, str]] = []
            y = 58.0

            def _flush_page() -> None:
                tw.write_text(page)
                for bar_rect, display_label in page_bars:
                    # Permanently embed opaque black rectangle into PDF content stream
                    page.draw_rect(
                        bar_rect, color=(0, 0, 0), fill=(0, 0, 0), width=0.5, overlay=True
                    )
                    fs = 9.5
                    max_label_w = max(20.0, bar_rect.width - 8.0)
                    while fs > 6.5 and font_obj.text_length(display_label, fontsize=fs) > max_label_w:
                        fs -= 0.5
                    label_w = font_obj.text_length(display_label, fontsize=fs)
                    tx = bar_rect.x0 + max(4.0, (bar_rect.width - label_w) / 2.0)
                    ty = bar_rect.y1 - max(3.5, (bar_rect.height - fs) / 2.0 + 0.5)
                    label_tw = pymupdf.TextWriter(page.rect)
                    label_tw.append((tx, ty), display_label, font=font_obj, fontsize=fs)
                    label_tw.write_text(page, color=(1, 1, 1), overlay=1)

            for raw_line in sec.splitlines():
                wrapped_lines = _wrap_preserving_tokens(raw_line, max_width=74)
                for wline in wrapped_lines:
                    if y > 780.0:
                        _flush_page()
                        page = pdf.new_page(width=595, height=842)
                        tw = pymupdf.TextWriter(page.rect)
                        page_bars = []
                        y = 58.0

                    if wline:
                        x = margin_x
                        segments = token_split_re.split(wline)
                        for seg in segments:
                            if not seg:
                                continue
                            is_token = bool(
                                _REDACTED_TOKEN_RE.fullmatch(seg) or seg in mask_display_map
                            )
                            if not is_token:
                                tw.append((x, y), seg, font=font_obj, fontsize=11)
                                x += font_obj.text_length(seg, fontsize=11)
                            else:
                                display_label = mask_display_map.get(seg, seg)
                                raw_len = token_raw_len.get(seg, max(14, len(seg)))
                                label_w = font_obj.text_length(display_label, fontsize=9.5)
                                full_region_w = max(label_w + 14.0, float(raw_len) * 6.4 + 14.0)
                                bar_w = min(full_region_w, max(label_w + 10.0, max_right_x - x))
                                if x + bar_w > max_right_x and x > margin_x:
                                    # Move redaction bar onto next line cleanly instead of clipping margin
                                    y += line_step
                                    if y > 780.0:
                                        _flush_page()
                                        page = pdf.new_page(width=595, height=842)
                                        tw = pymupdf.TextWriter(page.rect)
                                        page_bars = []
                                        y = 58.0
                                    x = margin_x
                                    bar_w = min(full_region_w, max_right_x - margin_x)

                                bar_rect = pymupdf.Rect(x, y - 11.5, x + bar_w, y + 3.5)
                                page_bars.append((bar_rect, display_label))
                                x += bar_w + 4.0
                    y += line_step

            _flush_page()

        # Defense-in-depth pass: if any unrejected raw value exists on any page, physically strip it
        for idx in range(pdf.page_count):
            page = pdf.load_page(idx)
            ptext = page.get_text("text") or ""
            removed_any = False
            for det in det_list:
                rv = (det.raw_value or "").strip()
                if rv and len(rv) >= 3 and rv in ptext:
                    for rect in page.search_for(rv):
                        page.add_redact_annot(rect, fill=(0, 0, 0))
                        removed_any = True
            if removed_any:
                page.apply_redactions()

        try:
            pdf.subset_fonts()
        except Exception:
            pass

        if strip_metadata:
            pdf.set_metadata({})
            try:
                pdf.del_xml_metadata()
            except Exception:
                pass

        pdf.save(str(output_path), garbage=4, deflate=True)
    finally:
        pdf.close()

    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RedactionError("Translated protected PDF failed to write cleanly.")

    return output_path, output_path.name


def redact_document_universal(
    source_path: Path,
    storage_root: Path,
    document_id: str,
    extension: str,
    detections: Iterable[DetectionRecord],
    extraction_pages: Optional[List[dict]] = None,
    strip_metadata: bool = True,
) -> UniversalRedactionResult:
    """
    Perform irreversible redaction across ALL supported formats (PDF, DOCX, PNG, JPG/JPEG, TXT/CSV/JSON/MD).
    Never overwrites the original file.
    """
    approved_dets = [d for d in detections if d.status in {"approved", "edited"}]
    if not approved_dets:
        raise RedactionError(
            "No approved or edited detections available for redaction. Review and approve detections first."
        )
    if not source_path.exists():
        raise RedactionError("Original uploaded file is missing from storage.")

    ext = extension.lower().lstrip(".")
    pages = extraction_pages or []

    if ext == "pdf":
        return _redact_pdf(source_path, storage_root, document_id, approved_dets, pages, strip_metadata)
    if ext == "docx":
        return _redact_docx(source_path, storage_root, document_id, approved_dets, strip_metadata)
    if ext in {"png", "jpg", "jpeg"}:
        return _redact_image(
            source_path, storage_root, document_id, ext, approved_dets, pages, strip_metadata
        )
    if ext in {"txt", "csv", "json", "md"}:
        return _redact_plain_text(
            source_path, storage_root, document_id, ext, approved_dets, strip_metadata
        )

    raise RedactionError(f"Permanent redaction is not supported for '.{ext}' files.")
