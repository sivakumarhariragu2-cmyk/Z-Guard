from dataclasses import dataclass
import io
from pathlib import Path
import re
from typing import Iterable, List, Optional
import uuid
import zipfile
import cv2
from docx import Document as DocxDocument
import numpy as np
from PIL import Image, ImageOps
import pymupdf

from app.core.security import build_safe_storage_path
from app.models.document import DetectionRecord
from app.services.ocr.router import OcrRouter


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


def _candidate_targets(det: DetectionRecord) -> List[str]:
    """
    Return ordered search targets for a detection.
    For edited detections, try the edited text first (e.g. corrected OCR/address), then
    fall back to the originally scanned raw_value when the edit was a custom mask label.
    """
    out: List[str] = []
    if det.status == "edited" and det.edited_replacement:
        rep = det.edited_replacement.strip()
        if rep and not (rep.startswith("[") and rep.endswith("]")):
            out.append(rep)
    if det.raw_value and det.raw_value not in out:
        out.append(det.raw_value)
    return out


def _mask_token(det: DetectionRecord) -> str:
    if det.status == "edited" and det.edited_replacement:
        if det.edited_replacement.startswith("[") and det.edited_replacement.endswith("]"):
            return det.edited_replacement
    return f"[REDACTED_{det.category.upper()}]"


def _norm_alnum(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "", s).lower()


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

            for det in page_dets:
                det_regions = 0
                for target in _candidate_targets(det):
                    # 1. Try digital PDF text search first
                    quads = page.search_for(target, quads=True)
                    if quads:
                        for quad in quads:
                            page.add_redact_annot(quad, fill=(0, 0, 0))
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
                            page.add_redact_annot(rect, fill=(0, 0, 0))
                            total_regions += 1
                            det_regions += 1
                            page_had_redactions = True
                    if det_regions > 0:
                        break

                if det_regions == 0:
                    unmatched_dets.append(f"{det.label} (Page {page_num})")

            if page_had_redactions:
                page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS)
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


def _replace_in_paragraph_runs(paragraph, target: str, replacement: str) -> int:
    """
    Replace target across possibly-split Word runs (<w:r>) while preserving run formatting.
    Returns number of replacements made.
    """
    if not paragraph.runs:
        return 0
    count = 0
    while True:
        full_text = "".join(r.text for r in paragraph.runs)
        idx = full_text.find(target)
        if idx == -1:
            break
        end_idx = idx + len(target)
        cursor = 0
        replaced_started = False
        for run in paragraph.runs:
            r_len = len(run.text)
            r_start = cursor
            r_end = cursor + r_len
            cursor = r_end

            if r_end <= idx or r_start >= end_idx:
                continue

            local_start = max(0, idx - r_start)
            local_end = min(r_len, end_idx - r_start)
            if not replaced_started:
                run.text = run.text[:local_start] + replacement + run.text[local_end:]
                replaced_started = True
            else:
                run.text = run.text[:local_start] + run.text[local_end:]
        count += 1
    return count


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
    for p in _iter_all_docx_paragraphs(doc):
        for det in approved_dets:
            for target in _candidate_targets(det):
                replaced = _replace_in_paragraph_runs(p, target, _mask_token(det))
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

    unmatched_docx = [det.label for det in approved_dets if det.id not in matched_det_ids]
    if total_replacements == 0 or unmatched_docx:
        if output_path.exists():
            output_path.unlink()
        raise RedactionError(
            "Could not locate matching text in the DOCX package for required redaction(s): "
            + (", ".join(unmatched_docx) or "all approved detections")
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
    for det in approved_dets:
        det_drawn = 0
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
                    cv2.rectangle(rgb, (x0, y0), (x1, y1), (0, 0, 0), thickness=-1)
                    regions_drawn += 1
                    det_drawn += 1
            if det_drawn > 0:
                break

        if det_drawn == 0:
            unmatched_image.append(det.label)

    if unmatched_image or regions_drawn == 0:
        raise RedactionError(
            "Could not map visual bounding boxes for required redaction(s): "
            + (", ".join(unmatched_image) if unmatched_image else "all approved detections")
            + ". Flagged for manual visual review."
        )

    clean_img = Image.fromarray(rgb)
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

    font_candidates = [
        Path("C:/Windows/Fonts/Nirmala.ttc"),
        Path("C:/Windows/Fonts/Nirmala.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSansTamil-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ]
    font_obj = None
    for cand in font_candidates:
        if cand.exists():
            font_obj = pymupdf.Font(fontfile=str(cand))
            break
    if font_obj is None:
        font_obj = pymupdf.Font("helv")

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
