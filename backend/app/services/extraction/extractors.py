from dataclasses import dataclass, field
import io
from pathlib import Path
import time
from typing import Dict, List, Optional, Tuple
import numpy as np
import pymupdf
from docx import Document as DocxDocument
from PIL import Image, ImageOps, UnidentifiedImageError

from app.services.extraction.language import detect_scripts
from app.services.ocr.preprocessing import preprocess_pil_image
from app.services.ocr.router import OcrRouter
from app.services.ocr.sarvam_provider import (
    SarvamDocumentAiProvider,
    SarvamError,
    SarvamPageExtraction,
)
from app.services.ocr.visual_lines import split_multiline_blocks_to_lines


class ExtractionError(Exception):
    """Raised when a document cannot be parsed or is corrupt."""


@dataclass
class ExtractedPage:
    page_number: int
    source: str  # "digital" | "ocr" | "hybrid"
    text: str
    engine: str
    confidence: Optional[float]
    needs_review: bool
    scripts: List[str] = field(default_factory=list)
    preprocessing_steps: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    ocr_lines: List[dict] = field(default_factory=list)
    ocr_dpi: int = 200
    has_missing_bbox: bool = False
    ocr_reviewed: bool = False
    original_text: Optional[str] = None


@dataclass
class ExtractionResult:
    document_id: str
    method: str  # "digital" | "ocr" | "hybrid"
    total_pages: int
    full_text: str
    pages: List[ExtractedPage]
    scripts_detected: List[str]
    needs_review: bool
    warnings: List[str]
    provider_used: str = "local"
    fallback_used: bool = False
    fallback_reason: Optional[str] = None
    cloud_consent_given: bool = False
    extraction_duration_ms: Optional[int] = None


_ocr_router = OcrRouter()


def _extract_pdf(
    path: Path,
    document_id: str,
    use_cloud_ocr: bool = False,
    cloud_consent: bool = False,
    content_type: str = "mixed",
    language: str = "en-IN",
    sarvam_provider: Optional[SarvamDocumentAiProvider] = None,
) -> ExtractionResult:
    if use_cloud_ocr and not cloud_consent:
        raise ValueError(
            "Explicit user consent is required before sending documents to Sarvam Cloud OCR."
        )

    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:
        raise ExtractionError(f"Failed to open PDF file: {exc}") from exc

    pages: List[ExtractedPage] = []
    all_warnings: List[str] = []
    has_digital = False
    has_ocr = False
    fallback_used = False
    fallback_reason: Optional[str] = None
    used_engines: List[str] = []

    try:
        if doc.page_count == 0:
            raise ExtractionError("PDF contains zero pages.")

        embedded_texts: List[str] = []
        page_dimensions: Dict[int, Tuple[float, float]] = {}
        needs_ocr_any = False

        for idx in range(doc.page_count):
            page = doc.load_page(idx)
            embedded = (page.get_text("text") or "").strip()
            embedded_texts.append(embedded)
            page_num = idx + 1
            page_dimensions[page_num] = (
                float(page.rect.width) * 200.0 / 72.0,
                float(page.rect.height) * 200.0 / 72.0,
            )
            if len(embedded) < 20:
                needs_ocr_any = True

        sarvam_pages: Dict[int, SarvamPageExtraction] = {}
        if use_cloud_ocr and needs_ocr_any:
            provider = sarvam_provider or SarvamDocumentAiProvider()
            try:
                sarvam_res = provider.parse_document(
                    file_bytes=path.read_bytes(),
                    filename=path.name,
                    mime_type="application/pdf",
                    page_dimensions=page_dimensions,
                    language=language,
                    content_type=content_type,
                )
                sarvam_pages = {p.page_number: p for p in sarvam_res.pages}
                all_warnings.extend(sarvam_res.warnings)
            except SarvamError as exc:
                fallback_used = True
                fallback_reason = str(exc)
                all_warnings.append(
                    f"Sarvam Cloud OCR unavailable ({exc}); fell back to local OCR."
                )

        for idx in range(doc.page_count):
            page = doc.load_page(idx)
            embedded_text = embedded_texts[idx]
            page_num = idx + 1

            # If embedded text is sufficient, treat as digital extraction
            if len(embedded_text) >= 20:
                has_digital = True
                used_engines.append("pymupdf")
                scripts = detect_scripts(embedded_text)
                pages.append(
                    ExtractedPage(
                        page_number=page_num,
                        source="digital",
                        text=embedded_text,
                        engine="pymupdf",
                        confidence=1.0,
                        needs_review=False,
                        scripts=scripts,
                    )
                )
            else:
                has_ocr = True
                sarvam_page = sarvam_pages.get(page_num)
                if sarvam_page is not None:
                    combined_text = sarvam_page.text or embedded_text
                    scripts = detect_scripts(combined_text)
                    page_warnings = list(sarvam_page.warnings)
                    source = "hybrid" if (embedded_text and sarvam_page.text) else "ocr"
                    used_engines.append("sarvam_document_ai")
                    all_warnings.extend([f"Page {page_num}: {w}" for w in page_warnings])
                    raw_lines = [
                        {"text": ln.text, "confidence": ln.confidence, "bbox": ln.bbox}
                        for ln in sarvam_page.lines
                    ]
                    if any("\n" in str(ln.get("text", "")) for ln in raw_lines):
                        pix_for_split = page.get_pixmap(dpi=200)
                        split_rgb = np.array(
                            Image.frombytes(
                                "RGB", [pix_for_split.width, pix_for_split.height], pix_for_split.samples
                            )
                        )
                        raw_lines = split_multiline_blocks_to_lines(split_rgb, raw_lines)
                    pages.append(
                        ExtractedPage(
                            page_number=page_num,
                            source=source,
                            text=combined_text,
                            engine="sarvam_document_ai",
                            confidence=sarvam_page.average_confidence,
                            needs_review=sarvam_page.needs_review or not bool(combined_text.strip()),
                            scripts=scripts,
                            preprocessing_steps=["cloud_sarvam_doc_ai"],
                            warnings=page_warnings,
                            ocr_lines=raw_lines,
                            ocr_dpi=200,
                            has_missing_bbox=sarvam_page.has_missing_bbox,
                        )
                    )
                else:
                    if use_cloud_ocr and not fallback_used:
                        fallback_used = True
                        fallback_reason = (
                            fallback_reason
                            or f"Sarvam did not return page {page_num}; used local OCR fallback."
                        )
                        all_warnings.append(
                            f"Page {page_num}: missing from Sarvam result; used local OCR fallback."
                        )

                    pix = page.get_pixmap(dpi=200)
                    pil_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                    preprocessed_rgb, prep_steps = preprocess_pil_image(pil_img)
                    ocr_res = _ocr_router.run_ocr(preprocessed_rgb)

                    combined_text = ocr_res.text or embedded_text
                    scripts = detect_scripts(combined_text)
                    page_warnings = list(ocr_res.warnings)
                    source = "hybrid" if (embedded_text and ocr_res.text) else "ocr"
                    used_engines.append(ocr_res.engine)

                    all_warnings.extend([f"Page {page_num}: {w}" for w in page_warnings])
                    pages.append(
                        ExtractedPage(
                            page_number=page_num,
                            source=source,
                            text=combined_text,
                            engine=ocr_res.engine,
                            confidence=ocr_res.average_confidence,
                            needs_review=ocr_res.needs_review or not bool(combined_text.strip()),
                            scripts=scripts,
                            preprocessing_steps=prep_steps,
                            warnings=page_warnings,
                            ocr_lines=[
                                {
                                    "text": ln.text,
                                    "confidence": ln.confidence,
                                    "bbox": ln.bbox,
                                }
                                for ln in ocr_res.lines
                            ],
                            ocr_dpi=200,
                        )
                    )
    finally:
        doc.close()

    method = "hybrid" if (has_digital and has_ocr) else ("ocr" if has_ocr else "digital")
    full_text = "\n\n".join(
        f"--- Page {p.page_number} ---\n{p.text}" for p in pages if p.text.strip()
    )
    all_scripts = sorted({s for p in pages for s in p.scripts if s != "Unknown"}) or ["Unknown"]
    needs_review = any(p.needs_review for p in pages)
    if "sarvam_document_ai" in used_engines:
        provider_used = "sarvam_document_ai"
    elif used_engines:
        provider_used = used_engines[0]
    else:
        provider_used = "pymupdf"

    return ExtractionResult(
        document_id=document_id,
        method=method,
        total_pages=len(pages),
        full_text=full_text,
        pages=pages,
        scripts_detected=all_scripts,
        needs_review=needs_review,
        warnings=all_warnings,
        provider_used=provider_used,
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        cloud_consent_given=bool(use_cloud_ocr and cloud_consent),
    )


def _extract_docx(path: Path, document_id: str) -> ExtractionResult:
    try:
        doc = DocxDocument(str(path))
    except Exception as exc:
        raise ExtractionError(f"Failed to open DOCX file: {exc}") from exc

    blocks: List[str] = []
    seen_header_footer: set[str] = set()
    for section in doc.sections:
        for hf in (
            section.header,
            section.first_page_header,
            section.even_page_header,
            section.footer,
            section.first_page_footer,
            section.even_page_footer,
        ):
            if hf is None:
                continue
            for para in hf.paragraphs:
                txt = para.text.strip()
                if txt and txt not in seen_header_footer:
                    seen_header_footer.add(txt)
                    blocks.append(txt)
            for table in hf.tables:
                for row in table.rows:
                    row_txt = " | ".join(c.text.strip().replace("\n", " ") for c in row.cells)
                    if row_txt.strip() and row_txt not in seen_header_footer:
                        seen_header_footer.add(row_txt)
                        blocks.append(row_txt)

    for para in doc.paragraphs:
        if para.text.strip():
            blocks.append(para.text.strip())

    for table_idx, table in enumerate(doc.tables, start=1):
        table_lines = [f"[Table {table_idx}]"]
        for row in table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            table_lines.append(" | ".join(cells))
        blocks.append("\n".join(table_lines))

    text = "\n\n".join(blocks).strip()
    scripts = detect_scripts(text)
    warnings = ["DOCX contains no extractable paragraphs or tables."] if not text else []

    page = ExtractedPage(
        page_number=1,
        source="digital",
        text=text,
        engine="python-docx",
        confidence=1.0 if text else 0.0,
        needs_review=not bool(text),
        scripts=scripts,
        warnings=warnings,
    )

    return ExtractionResult(
        document_id=document_id,
        method="digital",
        total_pages=1,
        full_text=text,
        pages=[page],
        scripts_detected=scripts,
        needs_review=page.needs_review,
        warnings=warnings,
        provider_used="python-docx",
    )


def _extract_image(
    path: Path,
    document_id: str,
    use_cloud_ocr: bool = False,
    cloud_consent: bool = False,
    content_type: str = "mixed",
    language: str = "en-IN",
    sarvam_provider: Optional[SarvamDocumentAiProvider] = None,
) -> ExtractionResult:
    if use_cloud_ocr and not cloud_consent:
        raise ValueError(
            "Explicit user consent is required before sending documents to Sarvam Cloud OCR."
        )

    ext = path.suffix.lower().lstrip(".")
    mime_type = "image/png" if ext == "png" else "image/jpeg"

    try:
        with Image.open(path) as img:
            exif_orient = int(img.getexif().get(274, 1) or 1)
            oriented = ImageOps.exif_transpose(img).convert("RGB")
            img_width, img_height = oriented.size
            oriented_rgb = np.array(oriented)
            upload_bytes: Optional[bytes] = None
            prep_steps: List[str] = []
            preprocessed_rgb = None
            if use_cloud_ocr:
                if exif_orient != 1:
                    buf = io.BytesIO()
                    fmt = "PNG" if ext == "png" else "JPEG"
                    oriented.save(buf, format=fmt, quality=95)
                    upload_bytes = buf.getvalue()
                else:
                    upload_bytes = path.read_bytes()
            else:
                preprocessed_rgb, prep_steps = preprocess_pil_image(img)
    except (UnidentifiedImageError, OSError) as exc:
        raise ExtractionError(f"Failed to decode image file: {exc}") from exc

    fallback_used = False
    fallback_reason: Optional[str] = None

    if use_cloud_ocr and upload_bytes is not None:
        provider = sarvam_provider or SarvamDocumentAiProvider()
        try:
            sarvam_res = provider.parse_document(
                file_bytes=upload_bytes,
                filename=path.name,
                mime_type=mime_type,
                page_dimensions={1: (float(img_width), float(img_height))},
                language=language,
                content_type=content_type,
            )
            if sarvam_res.pages:
                sp = sarvam_res.pages[0]
                scripts = detect_scripts(sp.text)
                warnings = list(sarvam_res.warnings) + list(sp.warnings)
                needs_rev = sp.needs_review or not bool(sp.text.strip())
                raw_lines = [
                    {"text": ln.text, "confidence": ln.confidence, "bbox": ln.bbox}
                    for ln in sp.lines
                ]
                if any("\n" in str(ln.get("text", "")) for ln in raw_lines):
                    raw_lines = split_multiline_blocks_to_lines(oriented_rgb, raw_lines)
                page = ExtractedPage(
                    page_number=1,
                    source="ocr",
                    text=sp.text,
                    engine="sarvam_document_ai",
                    confidence=sp.average_confidence,
                    needs_review=needs_rev,
                    scripts=scripts,
                    preprocessing_steps=(
                        ["exif_upright_only", "cloud_sarvam_doc_ai"]
                        if exif_orient != 1
                        else ["cloud_sarvam_doc_ai"]
                    ),
                    warnings=warnings,
                    ocr_lines=raw_lines,
                    ocr_dpi=0,
                    has_missing_bbox=sp.has_missing_bbox,
                )
                return ExtractionResult(
                    document_id=document_id,
                    method="ocr",
                    total_pages=1,
                    full_text=sp.text,
                    pages=[page],
                    scripts_detected=scripts,
                    needs_review=needs_rev,
                    warnings=warnings,
                    provider_used="sarvam_document_ai",
                    fallback_used=False,
                    fallback_reason=None,
                    cloud_consent_given=True,
                )
            fallback_used = True
            fallback_reason = "Sarvam Document AI returned no extracted pages; used local OCR fallback."
        except SarvamError as exc:
            fallback_used = True
            fallback_reason = str(exc)

    if preprocessed_rgb is None:
        with Image.open(path) as img:
            preprocessed_rgb, prep_steps = preprocess_pil_image(img)

    ocr_res = _ocr_router.run_ocr(preprocessed_rgb)
    scripts = detect_scripts(ocr_res.text)
    combined_warnings = list(ocr_res.warnings)
    if fallback_used and fallback_reason:
        combined_warnings.insert(0, f"Sarvam Cloud OCR fallback: {fallback_reason}")

    page = ExtractedPage(
        page_number=1,
        source="ocr",
        text=ocr_res.text,
        engine=ocr_res.engine,
        confidence=ocr_res.average_confidence,
        needs_review=ocr_res.needs_review,
        scripts=scripts,
        preprocessing_steps=prep_steps,
        warnings=combined_warnings,
        ocr_lines=[
            {"text": ln.text, "confidence": ln.confidence, "bbox": ln.bbox}
            for ln in ocr_res.lines
        ],
        ocr_dpi=0,
    )

    return ExtractionResult(
        document_id=document_id,
        method="ocr",
        total_pages=1,
        full_text=ocr_res.text,
        pages=[page],
        scripts_detected=scripts,
        needs_review=page.needs_review,
        warnings=combined_warnings,
        provider_used=ocr_res.engine,
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        cloud_consent_given=bool(use_cloud_ocr and cloud_consent),
    )


def _extract_plain_text(path: Path, document_id: str) -> ExtractionResult:
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as exc:
        raise ExtractionError(f"Failed to read text file: {exc}") from exc

    scripts = detect_scripts(text)
    page = ExtractedPage(
        page_number=1,
        source="digital",
        text=text,
        engine="utf8-reader",
        confidence=1.0 if text else 0.0,
        needs_review=not bool(text),
        scripts=scripts,
        warnings=[] if text else ["Text file is empty."],
    )

    return ExtractionResult(
        document_id=document_id,
        method="digital",
        total_pages=1,
        full_text=text,
        pages=[page],
        scripts_detected=scripts,
        needs_review=page.needs_review,
        warnings=page.warnings,
        provider_used="utf8-reader",
    )


def extract_document(
    path: Path,
    extension: str,
    document_id: str,
    use_cloud_ocr: bool = False,
    cloud_consent: bool = False,
    content_type: str = "mixed",
    language: str = "en-IN",
    sarvam_provider: Optional[SarvamDocumentAiProvider] = None,
) -> ExtractionResult:
    t0 = time.perf_counter()
    ext = extension.lower().lstrip(".")
    if ext == "pdf":
        result = _extract_pdf(
            path,
            document_id,
            use_cloud_ocr=use_cloud_ocr,
            cloud_consent=cloud_consent,
            content_type=content_type,
            language=language,
            sarvam_provider=sarvam_provider,
        )
    elif ext == "docx":
        result = _extract_docx(path, document_id)
    elif ext in {"png", "jpg", "jpeg"}:
        result = _extract_image(
            path,
            document_id,
            use_cloud_ocr=use_cloud_ocr,
            cloud_consent=cloud_consent,
            content_type=content_type,
            language=language,
            sarvam_provider=sarvam_provider,
        )
    elif ext in {"txt", "csv", "json", "md"}:
        result = _extract_plain_text(path, document_id)
    else:
        raise ExtractionError(f"Extraction is not implemented for '.{ext}' files.")

    result.extraction_duration_ms = max(1, int(round((time.perf_counter() - t0) * 1000)))
    return result
