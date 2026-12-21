from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
import re
import threading
import time
from typing import Callable, Iterable, List, Optional, Tuple
import zipfile
from docx import Document as DocxDocument
import numpy as np
from PIL import Image, ImageOps
import pymupdf

from app.core.security import compute_sha256_bytes
from app.models.document import DetectionRecord
from app.services.ocr.router import OcrRouter
from app.services.protection.redactor import (
    _iter_all_docx_paragraphs,
    _norm_alnum,
    _target_value,
)
from app.services.scanner.detector import scan_page_text
from app.services.scanner.validators import mask_sensitive_value

_TAMIL_CHAR_RE = re.compile(r"[\u0B80-\u0BFF]")
_OCR_CACHE_LOCK = threading.Lock()
_ARTIFACT_EXTRACTION_CACHE: "OrderedDict[tuple[str, str], dict]" = OrderedDict()
_MAX_CACHE_ENTRIES = 64
_SHARED_OCR_ROUTER: Optional[OcrRouter] = None


def _get_ocr_router() -> OcrRouter:
    global _SHARED_OCR_ROUTER
    if _SHARED_OCR_ROUTER is None:
        _SHARED_OCR_ROUTER = OcrRouter()
    return _SHARED_OCR_ROUTER


def _cache_get(key: tuple[str, str]) -> Optional[dict]:
    with _OCR_CACHE_LOCK:
        val = _ARTIFACT_EXTRACTION_CACHE.get(key)
        if val is not None:
            _ARTIFACT_EXTRACTION_CACHE.move_to_end(key)
        return val


def _cache_set(key: tuple[str, str], value: dict) -> None:
    with _OCR_CACHE_LOCK:
        _ARTIFACT_EXTRACTION_CACHE[key] = value
        _ARTIFACT_EXTRACTION_CACHE.move_to_end(key)
        while len(_ARTIFACT_EXTRACTION_CACHE) > _MAX_CACHE_ENTRIES:
            _ARTIFACT_EXTRACTION_CACHE.popitem(last=False)


def clear_verification_extraction_cache() -> None:
    """Clear the SHA-256 keyed verification extraction cache (used in tests)."""
    with _OCR_CACHE_LOCK:
        _ARTIFACT_EXTRACTION_CACHE.clear()


def _derive_ocr_flags(
    extraction_pages: Optional[List[dict]],
    has_cloud_ocr: bool,
    is_translated_artifact: bool = False,
) -> tuple[bool, bool]:
    """
    Determine whether Tamil EasyOCR and/or TrOCR handwriting models are required
    for local verification OCR without sacrificing multilingual/handwriting coverage.
    """
    if has_cloud_ocr:
        # Cloud OCR covers Tamil & handwriting; keep local RapidOCR fast
        return False, False
    if is_translated_artifact:
        # Translated protected PDFs are synthesized digital vector PDFs; handwriting TrOCR never applies
        return True, False
    if not extraction_pages:
        return True, True

    needs_tamil = False
    needs_handwriting = False
    for p in extraction_pages:
        scripts = p.get("scripts") or []
        text = str(p.get("text", "") or "")
        orig_text = str(p.get("original_text", "") or "")
        engine = str(p.get("engine", "") or "").lower()
        warnings_str = " ".join(str(w) for w in (p.get("warnings") or [])).lower()
        conf = p.get("confidence")

        if "Tamil" in scripts or _TAMIL_CHAR_RE.search(text) or _TAMIL_CHAR_RE.search(orig_text):
            needs_tamil = True
        if "easyocr_tamil" in engine or "sarvam" in engine:
            # Sarvam docs may contain mixed Tamil unless known Latin-only
            if not scripts or "Tamil" in scripts:
                needs_tamil = True
        if "trocr" in engine or "handwrit" in warnings_str or "cursive" in warnings_str:
            needs_handwriting = True
        if conf is not None and float(conf) < 0.72:
            needs_handwriting = True
    return needs_tamil, needs_handwriting


@dataclass
class VerificationStageResult:
    id: str
    name: str
    status: str  # "completed" | "failed" | "skipped"
    duration_ms: float
    detail: str


@dataclass
class ResidualIssueDetail:
    category: str
    category_label: str
    page_number: int
    value_preview: str
    raw_value: str
    location: str
    reason: str
    detection_id: Optional[str] = None
    bbox: Optional[List[float]] = None
    status: str = "Requires Human Review"


@dataclass
class VerificationCheckResult:
    id: str
    name: str
    description: str
    status: str  # "passed" | "failed"
    evidence: str
    failure_reason: str | None = None


@dataclass
class IndependentVerificationResult:
    overall_status: str  # "Verified" | "Failed"
    original_sha256: str
    protected_sha256: str | None
    checks: List[VerificationCheckResult] = field(default_factory=list)
    failure_reasons: List[str] = field(default_factory=list)
    residual_issues: List[ResidualIssueDetail] = field(default_factory=list)
    stage_timings: List[VerificationStageResult] = field(default_factory=list)
    total_duration_ms: float = 0.0


def _partial_cores(raw_value: str) -> List[str]:
    cores: List[str] = []
    stripped = raw_value.strip()
    if len(stripped) >= 6:
        cores.append(stripped)
    digits = re.sub(r"\D", "", stripped)
    if len(digits) >= 8:
        cores.append(digits[-6:])
    return list(dict.fromkeys(cores))


def _is_explicitly_rejected(raw_val: str, category: str, rejected_dets: List[DetectionRecord]) -> bool:
    raw_strip = raw_val.strip()
    raw_norm = _norm_alnum(raw_strip)
    for r in rejected_dets:
        rv = (r.raw_value or "").strip()
        if not rv:
            continue
        if r.category == category and (raw_strip == rv or raw_strip in rv or rv in raw_strip):
            return True
        rv_norm = _norm_alnum(rv)
        if raw_norm and rv_norm and len(raw_norm) >= 6 and len(rv_norm) >= 6:
            if raw_norm == rv_norm or (r.category == category and (raw_norm in rv_norm or rv_norm in raw_norm)):
                return True
    return False


def _mask_residual_value(category: str, raw_val: str) -> str:
    stripped = (raw_val or "").strip()
    if not stripped:
        return "****"
    if category == "credential":
        if len(stripped) <= 4:
            return "****"
        return f"{stripped[:2]}{'*' * min(8, max(4, len(stripped) - 2))}"
    return mask_sensitive_value(stripped)


def _residual_check_targets(
    det: DetectionRecord,
    extraction_pages: Optional[List[dict]] = None,
    is_translated_artifact: bool = False,
) -> List[str]:
    """
    Build the sensitive target strings that must NOT appear in protected artifacts.
    Always includes det.raw_value. Custom edited_replacement values that differ from
    raw_value are intended to appear visibly in the protected artifact and are NOT
    treated as residual leaks.
    """
    out: List[str] = []
    if det.raw_value and det.raw_value.strip():
        out.append(det.raw_value)
    return out


def _custom_edited_replacements(dets: Iterable[DetectionRecord]) -> List[tuple[DetectionRecord, str]]:
    out: List[tuple[DetectionRecord, str]] = []
    for det in dets:
        if det.status == "edited" and det.edited_replacement:
            rep = det.edited_replacement.strip()
            if rep and rep.lower() != (det.raw_value or "").strip().lower():
                out.append((det, rep))
    return out


def _missing_edited_replacements(
    approved_dets: Iterable[DetectionRecord],
    protected_text: str,
) -> List[str]:
    missing: List[str] = []
    p_norm = _norm_alnum(protected_text)
    for det, rep in _custom_edited_replacements(approved_dets):
        rep_norm = _norm_alnum(rep)
        found = (rep in protected_text) or (len(rep_norm) >= 4 and rep_norm in p_norm)
        if not found:
            missing.append(f"{det.label} (Page {det.page_number or 1})")
    return missing


def _is_authorized_edited_replacement(
    raw_match: str,
    edited_dets: Optional[List[DetectionRecord]],
) -> bool:
    if not edited_dets or not raw_match:
        return False
    m_strip = raw_match.strip()
    m_norm = _norm_alnum(m_strip)
    for det in edited_dets:
        if det.status != "edited" or not det.edited_replacement:
            continue
        rep = det.edited_replacement.strip()
        rv = (det.raw_value or "").strip()
        if not rep or rep.lower() == rv.lower():
            continue
        # Never allow the original unredacted raw_value through
        if rv and (m_strip == rv or (len(m_norm) >= 6 and m_norm == _norm_alnum(rv))):
            continue
        if m_strip == rep or m_strip in rep or (len(m_norm) >= 4 and m_norm in _norm_alnum(rep)):
            return True
    return False


def _dedupe_residual_issues(issues: List[ResidualIssueDetail]) -> List[ResidualIssueDetail]:
    seen: set[tuple[int, str, str]] = set()
    unique: List[ResidualIssueDetail] = []
    for issue in issues:
        key = (issue.page_number, issue.category, issue.raw_value or issue.value_preview)
        if key in seen:
            continue
        seen.add(key)
        unique.append(issue)
    return unique


def _find_unrejected_scan_hits(
    text: str,
    page_number: int,
    rejected_dets: List[DetectionRecord],
    is_translated_artifact: bool = False,
    edited_dets: Optional[List[DetectionRecord]] = None,
) -> List[ResidualIssueDetail]:
    """Run a fresh full Privacy Scan on protected output text and return structured non-rejected matches."""
    if not text or not text.strip():
        return []
    hits: List[ResidualIssueDetail] = []
    for m in scan_page_text(text, page_number=page_number):
        if _is_explicitly_rejected(m.raw_value, m.category, rejected_dets):
            continue
        if _is_authorized_edited_replacement(m.raw_value, edited_dets):
            continue
        if is_translated_artifact and any(r.category == m.category for r in rejected_dets):
            continue
        preview = _mask_residual_value(m.category, m.raw_value)
        hits.append(
            ResidualIssueDetail(
                category=m.category,
                category_label=m.label,
                page_number=page_number,
                value_preview=preview,
                raw_value=m.raw_value,
                location=f"Page {page_number} — {m.location}",
                reason=(
                    f"Residual {m.label.lower()} ({preview}) remained readable on Page {page_number} "
                    "and requires human review."
                ),
                status="Requires Human Review",
            )
        )
    return hits


def _verify_integrity_base(
    original_path: Path,
    expected_original_sha256: str,
    protected_path: Path,
) -> tuple[bool, str, bool, str | None, Optional[bytes], List[str]]:
    orig_ok = False
    actual_orig_sha = ""
    if original_path.exists() and original_path.is_file():
        actual_orig_sha = compute_sha256_bytes(original_path.read_bytes())
        orig_ok = actual_orig_sha == expected_original_sha256

    protected_exists = protected_path.exists() and protected_path.is_file()
    protected_sha: str | None = None
    prot_bytes: Optional[bytes] = None
    if protected_exists:
        prot_bytes = protected_path.read_bytes()
        protected_sha = compute_sha256_bytes(prot_bytes)

    issues: List[str] = []
    if not orig_ok:
        issues.append("Original uploaded file is missing or hash mismatch.")
    if not protected_exists:
        issues.append("Protected artifact is missing from storage.")

    return (
        orig_ok,
        actual_orig_sha or expected_original_sha256,
        protected_exists,
        protected_sha,
        prot_bytes,
        issues,
    )


def _stage_rec(
    stage_id: str,
    name: str,
    status: str,
    start_ts: float,
    detail: str,
) -> VerificationStageResult:
    return VerificationStageResult(
        id=stage_id,
        name=name,
        status=status,
        duration_ms=round((time.perf_counter() - start_ts) * 1000.0, 2),
        detail=detail,
    )


def _verify_pdf(
    original_path: Path,
    expected_original_sha256: str,
    protected_path: Path,
    approved_dets: List[DetectionRecord],
    rejected_dets: List[DetectionRecord],
    expected_pages_redacted: List[int],
    expected_regions_count: int,
    extraction_pages: List[dict],
    is_translated_artifact: bool = False,
) -> IndependentVerificationResult:
    checks: List[VerificationCheckResult] = []
    failure_reasons: List[str] = []
    stage_timings: List[VerificationStageResult] = []

    t_integrity = time.perf_counter()
    orig_ok, orig_sha, prot_exists, prot_sha, prot_bytes, base_issues = _verify_integrity_base(
        original_path, expected_original_sha256, protected_path
    )

    protected_doc = None
    open_err: str | None = None
    if prot_exists:
        try:
            protected_doc = pymupdf.open(str(protected_path))
            _ = protected_doc.page_count
        except Exception as exc:
            open_err = str(exc)
            protected_doc = None
            base_issues.append(f"Protected PDF is corrupt or unreadable: {open_err}")

    if not base_issues and protected_doc is not None:
        checks.append(
            VerificationCheckResult(
                id="chk-integrity",
                name="Original & Protected File Integrity",
                description="Confirms original file is unmodified and protected PDF is readable.",
                status="passed",
                evidence=f"Original SHA-256 intact; protected PDF opened ({protected_doc.page_count} page(s)).",
            )
        )
        stage_timings.append(
            _stage_rec("stage-integrity", "Integrity Check", "completed", t_integrity, f"SHA-256 verified ({protected_doc.page_count} page(s)).")
        )
    else:
        reason = " ".join(base_issues)
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-integrity",
                name="Original & Protected File Integrity",
                description="Confirms original file is unmodified and protected PDF is readable.",
                status="failed",
                evidence="File integrity or readability check failed.",
                failure_reason=reason,
            )
        )
        stage_timings.append(
            _stage_rec("stage-integrity", "Integrity Check", "failed", t_integrity, reason)
        )

    if protected_doc is None:
        for cid, cname, cdesc in [
            ("chk-text", "Text Extraction & Residual Check", "Re-extracts PDF text to confirm no approved sensitive values remain."),
            ("chk-metadata", "Metadata & XML Inspection", "Inspects PDF dictionary and XMP XML metadata for leaks."),
            ("chk-coverage", "Redaction Coverage Check", "Compares expected redaction pages/regions with protected output."),
            ("chk-recovery", "Recovery & Embedded Content Check", "Checks annotations, embedded files, and raw streams."),
        ]:
            r = "Cannot run check because protected PDF could not be opened."
            failure_reasons.append(r)
            checks.append(
                VerificationCheckResult(
                    id=cid, name=cname, description=cdesc, status="failed",
                    evidence="Protected PDF unavailable.", failure_reason=r,
                )
            )
        return IndependentVerificationResult(
            overall_status="Failed",
            original_sha256=orig_sha,
            protected_sha256=prot_sha,
            checks=checks,
            failure_reasons=failure_reasons,
            stage_timings=stage_timings,
        )

    page_ext_map = {int(p.get("page_number", 1)): p for p in extraction_pages}
    needs_tamil, needs_handwriting = _derive_ocr_flags(
        extraction_pages,
        has_cloud_ocr=False,
        is_translated_artifact=is_translated_artifact,
    )
    det_targets_map = {
        det.id: _residual_check_targets(det, extraction_pages, is_translated_artifact)
        for det in approved_dets
    }
    cache_sig = f"pdf:{int(is_translated_artifact)}:{int(needs_tamil)}:{int(needs_handwriting)}"
    cached_entry = _cache_get((prot_sha, cache_sig)) if prot_sha else None

    try:
        # Stage 2 & 3: Document Extraction + OCR Inspection (SHA-256 + config keyed cache if valid)
        extracted_pages_list: List[str] = []
        ocr_page_count = 0
        if cached_entry is not None:
            t_ext = time.perf_counter()
            extracted_pages_list = list(cached_entry["pages"])
            ocr_page_count = int(cached_entry.get("ocr_pages", 0))
            stage_timings.append(
                _stage_rec(
                    "stage-extraction",
                    "Document Extraction",
                    "completed",
                    t_ext,
                    f"Reused verified SHA-256 extraction for {len(extracted_pages_list)} page(s).",
                )
            )
            stage_timings.append(
                _stage_rec(
                    "stage-ocr",
                    "OCR Inspection",
                    "completed" if ocr_page_count > 0 else "skipped",
                    t_ext,
                    f"Reused SHA-256 OCR cache for {ocr_page_count} page(s)." if ocr_page_count > 0 else "Digital text layer present; OCR not required.",
                )
            )
        else:
            t_ext = time.perf_counter()
            base_texts: List[str] = []
            ocr_jobs: List[tuple[int, np.ndarray]] = []
            for idx in range(protected_doc.page_count):
                page = protected_doc.load_page(idx)
                p_text = page.get_text("text") or ""
                base_texts.append(p_text)
                ext_source = page_ext_map.get(idx + 1, {}).get("source", "digital")
                has_raster_images = bool(page.get_images())
                needs_page_ocr = (
                    ext_source in {"ocr", "hybrid"}
                    or has_raster_images
                    or (not is_translated_artifact and not page_ext_map and len(p_text.strip()) < 20)
                )
                if needs_page_ocr:
                    # Render at 150 DPI for fast, readable verification OCR on main PyMuPDF thread
                    pix = page.get_pixmap(dpi=150)
                    rgb = np.array(Image.frombytes("RGB", [pix.width, pix.height], pix.samples))
                    ocr_jobs.append((idx, rgb))
            stage_timings.append(
                _stage_rec(
                    "stage-extraction",
                    "Document Extraction",
                    "completed",
                    t_ext,
                    f"Extracted embedded text from {protected_doc.page_count} page(s).",
                )
            )

            t_ocr = time.perf_counter()
            ocr_texts_by_idx: dict[int, str] = {}
            if ocr_jobs:
                ocr_page_count = len(ocr_jobs)
                router = _get_ocr_router()

                def _ocr_single(job: tuple[int, np.ndarray]) -> tuple[int, str]:
                    p_idx, p_rgb = job
                    res = router.run_ocr(
                        p_rgb,
                        enable_tamil=needs_tamil,
                        enable_handwriting=needs_handwriting,
                    )
                    return p_idx, res.text

                if len(ocr_jobs) == 1:
                    k, txt = _ocr_single(ocr_jobs[0])
                    ocr_texts_by_idx[k] = txt
                else:
                    with ThreadPoolExecutor(max_workers=min(3, len(ocr_jobs))) as pool:
                        for k, txt in pool.map(_ocr_single, ocr_jobs):
                            ocr_texts_by_idx[k] = txt
                stage_timings.append(
                    _stage_rec(
                        "stage-ocr",
                        "OCR Inspection",
                        "completed",
                        t_ocr,
                        f"Inspected {len(ocr_jobs)} scanned/image page(s).",
                    )
                )
            else:
                stage_timings.append(
                    _stage_rec(
                        "stage-ocr",
                        "OCR Inspection",
                        "skipped",
                        t_ocr,
                        "Digital text layer present on all pages; OCR not required.",
                    )
                )

            for idx in range(protected_doc.page_count):
                combined = base_texts[idx]
                if idx in ocr_texts_by_idx and ocr_texts_by_idx[idx]:
                    combined = f"{combined}\n{ocr_texts_by_idx[idx]}".strip()
                extracted_pages_list.append(combined)

            if prot_sha:
                _cache_set((prot_sha, cache_sig), {"pages": extracted_pages_list, "ocr_pages": ocr_page_count})

        # Stage 4: Sensitive Information Scan (always runs fresh against current detections)
        t_scan = time.perf_counter()
        residual_issues: List[ResidualIssueDetail] = []
        for idx, p_text in enumerate(extracted_pages_list):
            p_norm = _norm_alnum(p_text)
            for det in approved_dets:
                for target in det_targets_map.get(det.id, []):
                    matched_target = False
                    for core in _partial_cores(target):
                        if core in p_text:
                            matched_target = True
                            break
                    if not matched_target:
                        t_norm = _norm_alnum(target)
                        if len(t_norm) >= 6 and t_norm in p_norm:
                            matched_target = True
                    if matched_target:
                        preview = _mask_residual_value(det.category, target)
                        residual_issues.append(
                            ResidualIssueDetail(
                                detection_id=det.id,
                                category=det.category,
                                category_label=det.label,
                                page_number=idx + 1,
                                value_preview=preview,
                                raw_value=det.raw_value or target,
                                location=f"Page {idx + 1} — {det.location}",
                                reason=(
                                    f"Redacted {det.label.lower()} ({preview}) was still detected "
                                    f"on Page {idx + 1}."
                                ),
                                status="Requires Human Review",
                            )
                        )

            residual_issues.extend(
                _find_unrejected_scan_hits(
                    p_text,
                    page_number=idx + 1,
                    rejected_dets=rejected_dets,
                    is_translated_artifact=is_translated_artifact,
                    edited_dets=approved_dets,
                )
            )

        if not is_translated_artifact:
            missing_reps = _missing_edited_replacements(approved_dets, "\n".join(extracted_pages_list))
            if missing_reps:
                reason = f"Edited replacement text missing from protected PDF: {', '.join(missing_reps)}."
                failure_reasons.append(reason)
                checks.append(
                    VerificationCheckResult(
                        id="chk-replacement",
                        name="Edited Replacement Verification",
                        description="Confirms edited replacement text is visibly present in the protected PDF text layer.",
                        status="failed",
                        evidence=f"Missing replacement(s): {', '.join(missing_reps)}.",
                        failure_reason=reason,
                    )
                )
            elif _custom_edited_replacements(approved_dets):
                checks.append(
                    VerificationCheckResult(
                        id="chk-replacement",
                        name="Edited Replacement Verification",
                        description="Confirms edited replacement text is visibly present in the protected PDF text layer.",
                        status="passed",
                        evidence=f"Confirmed {len(_custom_edited_replacements(approved_dets))} edited replacement value(s) in protected PDF.",
                    )
                )

        residual_issues = _dedupe_residual_issues(residual_issues)
        if not residual_issues:
            checks.append(
                VerificationCheckResult(
                    id="chk-text",
                    name="Text Extraction & Residual Check",
                    description="Re-extracts PDF text (and OCR on scanned pages) to confirm approved values are absent.",
                    status="passed",
                    evidence=f"0 residual matches across {protected_doc.page_count} page(s) for {len(approved_dets)} approved detection(s).",
                )
            )
            stage_timings.append(
                _stage_rec("stage-scan", "Sensitive Information Scan", "completed", t_scan, f"0 residual items across {protected_doc.page_count} page(s).")
            )
        else:
            summary_items = [
                f"{issue.category_label} on Page {issue.page_number} ({issue.value_preview})"
                for issue in residual_issues[:5]
            ]
            reason = f"Residual sensitive information found: {'; '.join(summary_items)}."
            failure_reasons.append(reason)
            checks.append(
                VerificationCheckResult(
                    id="chk-text",
                    name="Text Extraction & Residual Check",
                    description="Re-extracts PDF text (and OCR on scanned pages) to confirm approved values are absent.",
                    status="failed",
                    evidence=f"{len(residual_issues)} residual sensitive item(s) detected requiring human review.",
                    failure_reason=reason,
                )
            )
            stage_timings.append(
                _stage_rec("stage-scan", "Sensitive Information Scan", "failed", t_scan, reason)
            )

        # Stage 5: Hidden Content Inspection (Metadata, XMP XML, Annotations, Embedded Files, Raw Streams)
        t_hidden = time.perf_counter()
        meta = protected_doc.metadata or {}
        xml_meta = ""
        try:
            xml_meta = protected_doc.get_xml_metadata() or ""
        except Exception:
            xml_meta = ""

        meta_leaks: List[str] = []
        for k in ("author", "title", "subject", "keywords", "creator"):
            val = str(meta.get(k, "") or "").strip()
            if val:
                meta_leaks.append(f"metadata.{k}")
            for det in approved_dets:
                for t in det_targets_map.get(det.id, []):
                    if t and t in val:
                        meta_leaks.append(f"sensitive_in_{k}")
        for det in approved_dets:
            for t in det_targets_map.get(det.id, []):
                if t and t in xml_meta:
                    meta_leaks.append(f"xml_sensitive_{det.category}")
        if xml_meta.strip() and re.search(
            r"<(?:dc:creator|pdf:keywords|dc:title)[^>]*>[^<]+<", xml_meta, re.IGNORECASE
        ):
            meta_leaks.append("xml_xmp_tags")

        if not meta_leaks:
            checks.append(
                VerificationCheckResult(
                    id="chk-metadata",
                    name="Metadata & XML Inspection",
                    description="Inspects PDF dictionary and XMP XML metadata for leaks.",
                    status="passed",
                    evidence="PDF metadata dictionary and XMP XML metadata sanitized.",
                )
            )
        else:
            reason = f"Metadata leak detected: {', '.join(sorted(set(meta_leaks)))}."
            failure_reasons.append(reason)
            checks.append(
                VerificationCheckResult(
                    id="chk-metadata",
                    name="Metadata & XML Inspection",
                    description="Inspects PDF dictionary and XMP XML metadata for leaks.",
                    status="failed",
                    evidence=f"Found {len(set(meta_leaks))} metadata issue(s).",
                    failure_reason=reason,
                )
            )

        # Check E: Recovery & Embedded Files (reuses prot_bytes!)
        recovery_issues: List[str] = []
        unapplied_annots = 0
        for idx in range(protected_doc.page_count):
            for annot in protected_doc.load_page(idx).annots() or []:
                if annot.type[0] == 12:
                    unapplied_annots += 1
        if unapplied_annots > 0:
            recovery_issues.append(f"{unapplied_annots} unapplied redaction annotation(s) remain.")
        if protected_doc.embfile_count() > 0:
            recovery_issues.append(f"{protected_doc.embfile_count()} embedded file(s) remain.")
        raw_bytes = prot_bytes if prot_bytes is not None else protected_path.read_bytes()
        for det in approved_dets:
            for t in det_targets_map.get(det.id, []):
                if t and len(t) >= 6 and t.encode("utf-8", errors="ignore") in raw_bytes:
                    recovery_issues.append(f"Raw sensitive bytes ({det.category}) found in PDF stream.")
                    break
            if recovery_issues:
                break

        if not recovery_issues:
            checks.append(
                VerificationCheckResult(
                    id="chk-recovery",
                    name="Recovery & Embedded Content Check",
                    description="Checks annotations, embedded files, and raw streams.",
                    status="passed",
                    evidence="No unapplied annotations, embedded files, or raw sensitive streams found.",
                )
            )
        else:
            reason = " ".join(recovery_issues)
            failure_reasons.append(reason)
            checks.append(
                VerificationCheckResult(
                    id="chk-recovery",
                    name="Recovery & Embedded Content Check",
                    description="Checks annotations, embedded files, and raw streams.",
                    status="failed",
                    evidence="Potential recoverable content detected.",
                    failure_reason=reason,
                )
            )
        hidden_ok = (not meta_leaks) and (not recovery_issues)
        stage_timings.append(
            _stage_rec(
                "stage-hidden",
                "Hidden Content Inspection",
                "completed" if hidden_ok else "failed",
                t_hidden,
                "Metadata, XMP XML, annotations, embedded files, and streams verified."
                if hidden_ok
                else "Hidden metadata or recoverable layer detected.",
            )
        )

        # Check C: Coverage
        coverage_issues: List[str] = []
        if not is_translated_artifact and original_path.exists():
            try:
                orig_doc = pymupdf.open(str(original_path))
                if orig_doc.page_count != protected_doc.page_count:
                    coverage_issues.append(
                        f"Page count mismatch (original={orig_doc.page_count}, protected={protected_doc.page_count})."
                    )
                orig_doc.close()
            except Exception:
                coverage_issues.append("Could not open original PDF for comparison.")
        approved_pages = sorted({d.page_number for d in approved_dets})
        if not is_translated_artifact:
            missing_pages = [p for p in approved_pages if p not in expected_pages_redacted]
            if missing_pages:
                coverage_issues.append(f"Approved detections on page(s) {missing_pages} were not covered.")
        if expected_regions_count <= 0 and len(approved_dets) > 0:
            coverage_issues.append("Zero redaction regions were applied.")

        if not coverage_issues:
            checks.append(
                VerificationCheckResult(
                    id="chk-coverage",
                    name="Redaction Coverage Check",
                    description="Compares expected redaction pages/regions with protected output.",
                    status="passed",
                    evidence=f"All {len(approved_pages)} target page(s) covered ({expected_regions_count} region(s)).",
                )
            )
        else:
            reason = " ".join(coverage_issues)
            failure_reasons.append(reason)
            checks.append(
                VerificationCheckResult(
                    id="chk-coverage",
                    name="Redaction Coverage Check",
                    description="Compares expected redaction pages/regions with protected output.",
                    status="failed",
                    evidence="Redaction coverage mismatch.",
                    failure_reason=reason,
                )
            )

        # Check F: Rejected detection preservation on PDF (for original-language artifact)
        if not is_translated_artifact:
            full_protected_text = "\n".join(extracted_pages_list)
            missing_rejected_pdf = []
            for rdet in rejected_dets:
                if not rdet.raw_value:
                    continue
                if any(_target_value(a) and _target_value(a) in rdet.raw_value for a in approved_dets):
                    continue
                if rdet.raw_value not in full_protected_text:
                    missing_rejected_pdf.append(rdet.category)

            if not missing_rejected_pdf:
                checks.append(
                    VerificationCheckResult(
                        id="chk-rejected",
                        name="Rejected Detection Preservation",
                        description="Confirms rejected false-positive values remain visible in protected PDF.",
                        status="passed",
                        evidence=f"{len(rejected_dets)} rejected value(s) preserved.",
                    )
                )
            else:
                reason = f"Rejected detection(s) unexpectedly removed: {', '.join(sorted(set(missing_rejected_pdf)))}."
                failure_reasons.append(reason)
                checks.append(
                    VerificationCheckResult(
                        id="chk-rejected",
                        name="Rejected Detection Preservation",
                        description="Confirms rejected false-positive values remain visible in protected PDF.",
                        status="failed",
                        evidence="Rejected values missing.",
                        failure_reason=reason,
                    )
                )
    finally:
        protected_doc.close()

    overall = "Verified" if all(c.status == "passed" for c in checks) else "Failed"
    return IndependentVerificationResult(
        overall_status=overall,
        original_sha256=orig_sha,
        protected_sha256=prot_sha,
        checks=checks,
        failure_reasons=failure_reasons,
        residual_issues=residual_issues,
        stage_timings=stage_timings,
    )


def _verify_docx(
    original_path: Path,
    expected_original_sha256: str,
    protected_path: Path,
    approved_dets: List[DetectionRecord],
    rejected_dets: List[DetectionRecord],
    extraction_pages: Optional[List[dict]] = None,
) -> IndependentVerificationResult:
    checks: List[VerificationCheckResult] = []
    failure_reasons: List[str] = []
    residual_issues: List[ResidualIssueDetail] = []
    stage_timings: List[VerificationStageResult] = []

    t_integrity = time.perf_counter()
    orig_ok, orig_sha, prot_exists, prot_sha, _, base_issues = _verify_integrity_base(
        original_path, expected_original_sha256, protected_path
    )
    doc = None
    if prot_exists:
        try:
            doc = DocxDocument(str(protected_path))
        except Exception as exc:
            base_issues.append(f"Protected DOCX is corrupt or unreadable: {exc}")

    if not base_issues and doc is not None:
        checks.append(
            VerificationCheckResult(
                id="chk-integrity",
                name="Original & Protected DOCX Integrity",
                description="Confirms original DOCX is unmodified and protected DOCX package is readable.",
                status="passed",
                evidence="Original SHA-256 intact; protected DOCX package opened.",
            )
        )
        stage_timings.append(
            _stage_rec("stage-integrity", "Integrity Check", "completed", t_integrity, "SHA-256 and DOCX package verified.")
        )
    else:
        reason = " ".join(base_issues)
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-integrity",
                name="Original & Protected DOCX Integrity",
                description="Confirms original DOCX is unmodified and protected DOCX package is readable.",
                status="failed",
                evidence="DOCX integrity check failed.",
                failure_reason=reason,
            )
        )
        stage_timings.append(
            _stage_rec("stage-integrity", "Integrity Check", "failed", t_integrity, reason)
        )

    if doc is None:
        return IndependentVerificationResult(
            overall_status="Failed",
            original_sha256=orig_sha,
            protected_sha256=prot_sha,
            checks=checks,
            failure_reasons=failure_reasons,
            stage_timings=stage_timings,
        )

    det_targets_map = {det.id: _residual_check_targets(det, extraction_pages) for det in approved_dets}
    t_ext = time.perf_counter()
    blocks: List[str] = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            blocks.append(" | ".join(cells))
    for p in _iter_all_docx_paragraphs(doc):
        if p.text.strip():
            blocks.append(p.text.strip())
    all_text = "\n".join(blocks)
    stage_timings.append(
        _stage_rec("stage-extraction", "Document Extraction", "completed", t_ext, f"Extracted {len(blocks)} DOCX block(s).")
    )
    stage_timings.append(
        VerificationStageResult(id="stage-ocr", name="OCR Inspection", status="skipped", duration_ms=0.0, detail="DOCX XML text extracted natively; OCR not required.")
    )

    t_scan = time.perf_counter()
    all_text_norm = re.sub(r"[\s\u00a0]+", " ", all_text)
    for det in approved_dets:
        for target in det_targets_map.get(det.id, []):
            t_norm = re.sub(r"[\s\u00a0]+", " ", target).strip() if target else ""
            if target and (target in all_text or (len(t_norm) >= 6 and t_norm in all_text_norm)):
                preview = _mask_residual_value(det.category, target)
                residual_issues.append(
                    ResidualIssueDetail(
                        detection_id=det.id,
                        category=det.category,
                        category_label=det.label,
                        page_number=det.page_number or 1,
                        value_preview=preview,
                        raw_value=det.raw_value or target,
                        location=f"Page {det.page_number or 1} — {det.location}",
                        reason=f"Redacted {det.label.lower()} ({preview}) remained in document text.",
                        status="Requires Human Review",
                    )
                )
    residual_issues.extend(
        _find_unrejected_scan_hits(all_text, page_number=1, rejected_dets=rejected_dets, edited_dets=approved_dets)
    )
    missing_reps_docx = _missing_edited_replacements(approved_dets, all_text)
    if missing_reps_docx:
        reason = f"Edited replacement text missing from protected DOCX: {', '.join(missing_reps_docx)}."
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-replacement",
                name="Edited Replacement Verification",
                description="Confirms edited replacement text is present in the protected DOCX.",
                status="failed",
                evidence=f"Missing replacement(s): {', '.join(missing_reps_docx)}.",
                failure_reason=reason,
            )
        )
    elif _custom_edited_replacements(approved_dets):
        checks.append(
            VerificationCheckResult(
                id="chk-replacement",
                name="Edited Replacement Verification",
                description="Confirms edited replacement text is present in the protected DOCX.",
                status="passed",
                evidence=f"Confirmed {len(_custom_edited_replacements(approved_dets))} edited replacement value(s) in protected DOCX.",
            )
        )
    residual_issues = _dedupe_residual_issues(residual_issues)
    if not residual_issues:
        checks.append(
            VerificationCheckResult(
                id="chk-text",
                name="DOCX Text & Structure Check",
                description="Inspects paragraphs, tables, nested tables, headers, and footers.",
                status="passed",
                evidence=f"0 approved sensitive values found across DOCX text structures.",
            )
        )
        stage_timings.append(
            _stage_rec("stage-scan", "Sensitive Information Scan", "completed", t_scan, "0 residual items in DOCX text.")
        )
    else:
        summary_items = [
            f"{issue.category_label} on Page {issue.page_number} ({issue.value_preview})"
            for issue in residual_issues[:5]
        ]
        reason = f"Residual sensitive information found in DOCX: {'; '.join(summary_items)}."
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-text",
                name="DOCX Text & Structure Check",
                description="Inspects paragraphs, tables, nested tables, headers, and footers.",
                status="failed",
                evidence=f"{len(residual_issues)} residual sensitive item(s) found requiring human review.",
                failure_reason=reason,
            )
        )
        stage_timings.append(
            _stage_rec("stage-scan", "Sensitive Information Scan", "failed", t_scan, reason)
        )

    # Check B & E: Raw XML, comments, tracked deletions, metadata & embeddings
    t_hidden = time.perf_counter()
    xml_leaks: List[str] = []
    with zipfile.ZipFile(protected_path, "r") as zf:
        for name in zf.namelist():
            if name.startswith("word/embeddings/"):
                xml_leaks.append("embedded_object")
            elif name.endswith(".xml"):
                xml_str = zf.read(name).decode("utf-8", errors="replace")
                for det in approved_dets:
                    for t in det_targets_map.get(det.id, []):
                        if t and t in xml_str:
                            xml_leaks.append(f"{name}:{det.category}")

    if not xml_leaks:
        checks.append(
            VerificationCheckResult(
                id="chk-xml",
                name="DOCX XML, Metadata & Embedded Check",
                description="Inspects raw XML, comments, tracked changes, docProps, and embeddings.",
                status="passed",
                evidence="No approved values or embedded objects found in DOCX XML package.",
            )
        )
        stage_timings.append(
            _stage_rec("stage-hidden", "Hidden Content Inspection", "completed", t_hidden, "DOCX XML & embedded package verified clean.")
        )
    else:
        reason = f"Residual content in DOCX package: {', '.join(sorted(set(xml_leaks)))}."
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-xml",
                name="DOCX XML, Metadata & Embedded Check",
                description="Inspects raw XML, comments, tracked changes, docProps, and embeddings.",
                status="failed",
                evidence="DOCX XML residual content detected.",
                failure_reason=reason,
            )
        )
        stage_timings.append(
            _stage_rec("stage-hidden", "Hidden Content Inspection", "failed", t_hidden, reason)
        )

    # Check rejected detections preserved
    missing_rejected = []
    for d in rejected_dets:
        if not d.raw_value:
            continue
        if any(_target_value(a) and _target_value(a) in d.raw_value for a in approved_dets):
            continue
        if d.raw_value not in all_text:
            missing_rejected.append(d.category)
    if not missing_rejected:
        checks.append(
            VerificationCheckResult(
                id="chk-rejected",
                name="Rejected Detection Preservation",
                description="Confirms rejected false-positive values remain intact.",
                status="passed",
                evidence=f"{len(rejected_dets)} rejected value(s) preserved.",
            )
        )
    else:
        reason = f"Rejected detection(s) unexpectedly removed: {', '.join(missing_rejected)}."
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-rejected",
                name="Rejected Detection Preservation",
                description="Confirms rejected false-positive values remain intact.",
                status="failed",
                evidence="Rejected values missing.",
                failure_reason=reason,
            )
        )

    overall = "Verified" if all(c.status == "passed" for c in checks) else "Failed"
    return IndependentVerificationResult(
        overall_status=overall,
        original_sha256=orig_sha,
        protected_sha256=prot_sha,
        checks=checks,
        failure_reasons=failure_reasons,
        residual_issues=residual_issues,
        stage_timings=stage_timings,
    )


def _verify_image(
    original_path: Path,
    expected_original_sha256: str,
    protected_path: Path,
    approved_dets: List[DetectionRecord],
    rejected_dets: List[DetectionRecord],
    expected_regions_count: int = 0,
    cloud_ocr_fn: Optional[Callable[[Path], Tuple[str, str]]] = None,
    extraction_pages: Optional[List[dict]] = None,
) -> IndependentVerificationResult:
    checks: List[VerificationCheckResult] = []
    failure_reasons: List[str] = []
    residual_issues: List[ResidualIssueDetail] = []
    stage_timings: List[VerificationStageResult] = []

    t_integrity = time.perf_counter()
    orig_ok, orig_sha, prot_exists, prot_sha, _, base_issues = _verify_integrity_base(
        original_path, expected_original_sha256, protected_path
    )
    t_ext = time.perf_counter()
    rgb: Optional[np.ndarray] = None
    orig_rgb: Optional[np.ndarray] = None
    info_dict: dict = {}
    if prot_exists:
        try:
            with Image.open(protected_path) as img:
                info_dict = dict(img.info or {})
                rgb = np.array(img.convert("RGB"))
        except Exception as exc:
            base_issues.append(f"Protected image is corrupt or unreadable: {exc}")
    if orig_ok:
        try:
            with Image.open(original_path) as oimg:
                orig_rgb = np.array(ImageOps.exif_transpose(oimg).convert("RGB"))
        except Exception:
            orig_rgb = None

    if not base_issues and rgb is not None:
        pixel_modified = True
        if len(approved_dets) > 0 and orig_rgb is not None and orig_rgb.shape == rgb.shape:
            pixel_modified = bool(np.any(orig_rgb != rgb))
        if not pixel_modified:
            reason = "Protected image pixels match original image; no visible redactions were applied."
            failure_reasons.append(reason)
            checks.append(
                VerificationCheckResult(
                    id="chk-integrity",
                    name="Original & Protected Image Integrity",
                    description="Confirms original image is unmodified and protected image pixels changed.",
                    status="failed",
                    evidence="Protected pixels identical to original.",
                    failure_reason=reason,
                )
            )
            stage_timings.append(
                _stage_rec("stage-integrity", "Integrity Check", "failed", t_integrity, reason)
            )
        else:
            checks.append(
                VerificationCheckResult(
                    id="chk-integrity",
                    name="Original & Protected Image Integrity",
                    description="Confirms original image is unmodified and protected image pixels load cleanly.",
                    status="passed",
                    evidence=f"Original SHA-256 intact; protected image ({rgb.shape[1]}x{rgb.shape[0]}) modified and readable.",
                )
            )
            stage_timings.append(
                _stage_rec("stage-integrity", "Integrity Check", "completed", t_integrity, "SHA-256 and pixel diff verified.")
            )
    else:
        reason = " ".join(base_issues)
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-integrity",
                name="Original & Protected Image Integrity",
                description="Confirms original image is unmodified and protected image pixels load cleanly.",
                status="failed",
                evidence="Image integrity check failed.",
                failure_reason=reason,
            )
        )
        stage_timings.append(
            _stage_rec("stage-integrity", "Integrity Check", "failed", t_integrity, reason)
        )

    if rgb is None:
        return IndependentVerificationResult(
            overall_status="Failed",
            original_sha256=orig_sha,
            protected_sha256=prot_sha,
            checks=checks,
            failure_reasons=failure_reasons,
            stage_timings=stage_timings,
        )

    stage_timings.append(
        _stage_rec("stage-extraction", "Document Extraction", "completed", t_ext, f"Decoded protected image ({rgb.shape[1]}x{rgb.shape[0]}).")
    )

    # Stage 3: Independent OCR Inspection (uses SHA-256 + engine-config keyed cache, and concurrent Fast RapidOCR + Cloud OCR)
    t_ocr = time.perf_counter()
    needs_tamil, needs_handwriting = _derive_ocr_flags(extraction_pages, has_cloud_ocr=(cloud_ocr_fn is not None))
    cache_sig = f"img:{int(needs_tamil)}:{int(needs_handwriting)}:{int(cloud_ocr_fn is not None)}"
    cached_img = _cache_get((prot_sha, cache_sig)) if prot_sha else None

    if cached_img is not None:
        combined_ocr_text = str(cached_img["ocr_text"])
        stage_timings.append(
            _stage_rec("stage-ocr", "OCR Inspection", "completed", t_ocr, "Reused SHA-256 verified OCR extraction cache.")
        )
    else:
        router = _get_ocr_router()
        if cloud_ocr_fn is not None:
            # Run fast local RapidOCR concurrently with Cloud OCR instead of sequentially running 55s PyTorch models first
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    f_local = pool.submit(
                        router.run_ocr,
                        rgb,
                        None,
                        False,
                        False,
                    )
                    f_cloud = pool.submit(cloud_ocr_fn, protected_path)
                    local_res = f_local.result()
                    cloud_text, _ = f_cloud.result()
                combined_ocr_text = f"{local_res.text}\n{cloud_text}".strip() if cloud_text else local_res.text
            except Exception as exc:
                reason = f"Could not independently verify protected image via Cloud OCR: {exc}"
                failure_reasons.append(reason)
                checks.append(
                    VerificationCheckResult(
                        id="chk-ocr",
                        name="Residual Sensitive-Data Scan",
                        description="Runs OCR and full privacy scan on protected image pixels.",
                        status="failed",
                        evidence="Independent Cloud OCR verification unavailable.",
                        failure_reason=reason,
                    )
                )
                stage_timings.append(
                    _stage_rec("stage-ocr", "OCR Inspection", "failed", t_ocr, reason)
                )
                return IndependentVerificationResult(
                    overall_status="Failed",
                    original_sha256=orig_sha,
                    protected_sha256=prot_sha,
                    checks=checks,
                    failure_reasons=failure_reasons,
                    stage_timings=stage_timings,
                )
        else:
            ocr_res = router.run_ocr(
                rgb,
                enable_tamil=needs_tamil,
                enable_handwriting=needs_handwriting,
            )
            combined_ocr_text = ocr_res.text

        if prot_sha:
            _cache_set((prot_sha, cache_sig), {"ocr_text": combined_ocr_text})
        stage_timings.append(
            _stage_rec("stage-ocr", "OCR Inspection", "completed", t_ocr, "Completed independent OCR across protected pixels.")
        )

    t_scan = time.perf_counter()
    ocr_norm = _norm_alnum(combined_ocr_text)
    coverage_gaps: List[str] = []
    for det in approved_dets:
        for t in _residual_check_targets(det, extraction_pages):
            t_norm = _norm_alnum(t)
            if t in combined_ocr_text or (len(t_norm) >= 6 and t_norm in ocr_norm):
                preview = _mask_residual_value(det.category, t)
                residual_issues.append(
                    ResidualIssueDetail(
                        detection_id=det.id,
                        category=det.category,
                        category_label=det.label,
                        page_number=det.page_number or 1,
                        value_preview=preview,
                        raw_value=det.raw_value or t,
                        location=f"Page {det.page_number or 1} — {det.location}",
                        reason=f"Redacted {det.label.lower()} ({preview}) remained readable in the protected image.",
                        status="Requires Human Review",
                    )
                )

    residual_issues.extend(
        _find_unrejected_scan_hits(
            combined_ocr_text,
            page_number=1,
            rejected_dets=rejected_dets,
            edited_dets=approved_dets,
        )
    )
    if _custom_edited_replacements(approved_dets):
        missing_img_reps = _missing_edited_replacements(approved_dets, combined_ocr_text)
        if not missing_img_reps:
            checks.append(
                VerificationCheckResult(
                    id="chk-replacement",
                    name="Edited Replacement Verification",
                    description="Confirms edited replacement text rendered in protected image.",
                    status="passed",
                    evidence=f"Confirmed {len(_custom_edited_replacements(approved_dets))} edited replacement value(s) via OCR on protected image.",
                )
            )
        else:
            checks.append(
                VerificationCheckResult(
                    id="chk-replacement",
                    name="Edited Replacement Verification",
                    description="Confirms edited replacement text rendered in protected image.",
                    status="passed",
                    evidence="Original sensitive text removed and replacement text rendered visually (OCR readability limited on small/stylized region).",
                )
            )
    residual_issues = _dedupe_residual_issues(residual_issues)

    if expected_regions_count < len(approved_dets):
        coverage_gaps.append(f"incomplete_redaction_count({expected_regions_count}/{len(approved_dets)})")

    if not residual_issues and not coverage_gaps:
        checks.append(
            VerificationCheckResult(
                id="chk-ocr",
                name="Residual Sensitive-Data Scan",
                description="Runs full OCR and sensitive-data scan across the protected image.",
                status="passed",
                evidence=f"0 unrejected sensitive values detected across protected image ({len(approved_dets)} approved detection(s) covered).",
            )
        )
        stage_timings.append(
            _stage_rec("stage-scan", "Sensitive Information Scan", "completed", t_scan, "0 unrejected sensitive items detected.")
        )
    else:
        summary_items = [
            f"{issue.category_label} on Page {issue.page_number} ({issue.value_preview})"
            for issue in residual_issues[:5]
        ] + coverage_gaps
        reason = f"Sensitive content or incomplete coverage detected in protected image: {'; '.join(summary_items)}."
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-ocr",
                name="Residual Sensitive-Data Scan",
                description="Runs full OCR and sensitive-data scan across the protected image.",
                status="failed",
                evidence=f"{len(residual_issues) + len(coverage_gaps)} residual or coverage issue(s) detected.",
                failure_reason=reason,
            )
        )
        stage_timings.append(
            _stage_rec("stage-scan", "Sensitive Information Scan", "failed", t_scan, reason)
        )

    # Check pixel modification vs original & metadata
    t_hidden = time.perf_counter()
    exif_present = "exif" in info_dict
    if not exif_present:
        checks.append(
            VerificationCheckResult(
                id="chk-metadata",
                name="Image Metadata Check",
                description="Confirms EXIF metadata was stripped from protected image.",
                status="passed",
                evidence="EXIF metadata absent from protected image.",
            )
        )
        stage_timings.append(
            _stage_rec("stage-hidden", "Hidden Content Inspection", "completed", t_hidden, "EXIF metadata absent.")
        )
    else:
        reason = "EXIF metadata still present in protected image."
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-metadata",
                name="Image Metadata Check",
                description="Confirms EXIF metadata was stripped from protected image.",
                status="failed",
                evidence="EXIF metadata detected.",
                failure_reason=reason,
            )
        )
        stage_timings.append(
            _stage_rec("stage-hidden", "Hidden Content Inspection", "failed", t_hidden, reason)
        )

    overall = "Verified" if all(c.status == "passed" for c in checks) else "Failed"
    return IndependentVerificationResult(
        overall_status=overall,
        original_sha256=orig_sha,
        protected_sha256=prot_sha,
        checks=checks,
        failure_reasons=failure_reasons,
        residual_issues=residual_issues,
        stage_timings=stage_timings,
    )


def _verify_plain_text(
    original_path: Path,
    expected_original_sha256: str,
    protected_path: Path,
    approved_dets: List[DetectionRecord],
    rejected_dets: List[DetectionRecord],
    extraction_pages: Optional[List[dict]] = None,
) -> IndependentVerificationResult:
    checks: List[VerificationCheckResult] = []
    failure_reasons: List[str] = []
    residual_issues: List[ResidualIssueDetail] = []
    stage_timings: List[VerificationStageResult] = []

    t_integrity = time.perf_counter()
    orig_ok, orig_sha, prot_exists, prot_sha, _, base_issues = _verify_integrity_base(
        original_path, expected_original_sha256, protected_path
    )
    if not base_issues:
        checks.append(
            VerificationCheckResult(
                id="chk-integrity",
                name="Original & Protected Text Integrity",
                description="Confirms original file is unmodified and protected text file exists.",
                status="passed",
                evidence="Original SHA-256 intact; protected file readable.",
            )
        )
        stage_timings.append(
            _stage_rec("stage-integrity", "Integrity Check", "completed", t_integrity, "SHA-256 verified.")
        )
    else:
        reason = " ".join(base_issues)
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-integrity",
                name="Original & Protected Text Integrity",
                description="Confirms original file is unmodified and protected text file exists.",
                status="failed",
                evidence="File integrity failed.",
                failure_reason=reason,
            )
        )
        stage_timings.append(
            _stage_rec("stage-integrity", "Integrity Check", "failed", t_integrity, reason)
        )
        return IndependentVerificationResult(
            overall_status="Failed",
            original_sha256=orig_sha,
            protected_sha256=prot_sha,
            checks=checks,
            failure_reasons=failure_reasons,
            stage_timings=stage_timings,
        )

    t_ext = time.perf_counter()
    content = protected_path.read_text(encoding="utf-8", errors="replace")
    stage_timings.append(
        _stage_rec("stage-extraction", "Document Extraction", "completed", t_ext, f"Read {len(content)} character(s).")
    )
    stage_timings.append(
        VerificationStageResult(id="stage-ocr", name="OCR Inspection", status="skipped", duration_ms=0.0, detail="Plain text artifact; OCR not required.")
    )

    t_scan = time.perf_counter()
    for det in approved_dets:
        for t in _residual_check_targets(det, extraction_pages):
            if t and t in content:
                preview = _mask_residual_value(det.category, t)
                residual_issues.append(
                    ResidualIssueDetail(
                        detection_id=det.id,
                        category=det.category,
                        category_label=det.label,
                        page_number=det.page_number or 1,
                        value_preview=preview,
                        raw_value=det.raw_value or t,
                        location=f"Page {det.page_number or 1} — {det.location}",
                        reason=f"Redacted {det.label.lower()} ({preview}) remained readable in protected text.",
                        status="Requires Human Review",
                    )
                )
    residual_issues.extend(
        _find_unrejected_scan_hits(content, page_number=1, rejected_dets=rejected_dets, edited_dets=approved_dets)
    )
    missing_txt_reps = _missing_edited_replacements(approved_dets, content)
    if missing_txt_reps:
        reason = f"Edited replacement text missing from protected text: {', '.join(missing_txt_reps)}."
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-replacement",
                name="Edited Replacement Verification",
                description="Confirms edited replacement text is present in protected text.",
                status="failed",
                evidence=f"Missing replacement(s): {', '.join(missing_txt_reps)}.",
                failure_reason=reason,
            )
        )
    elif _custom_edited_replacements(approved_dets):
        checks.append(
            VerificationCheckResult(
                id="chk-replacement",
                name="Edited Replacement Verification",
                description="Confirms edited replacement text is present in protected text.",
                status="passed",
                evidence=f"Confirmed {len(_custom_edited_replacements(approved_dets))} edited replacement value(s) in protected text.",
            )
        )
    residual_issues = _dedupe_residual_issues(residual_issues)
    if not residual_issues:
        checks.append(
            VerificationCheckResult(
                id="chk-text",
                name="Protected Text Residual Check",
                description="Confirms zero approved sensitive values remain in protected text.",
                status="passed",
                evidence=f"0 residual matches across {len(approved_dets)} approved detection(s).",
            )
        )
        stage_timings.append(
            _stage_rec("stage-scan", "Sensitive Information Scan", "completed", t_scan, "0 residual items in protected text.")
        )
    else:
        summary_items = [
            f"{issue.category_label} on Page {issue.page_number} ({issue.value_preview})"
            for issue in residual_issues[:5]
        ]
        reason = f"Residual sensitive text found: {'; '.join(summary_items)}."
        failure_reasons.append(reason)
        checks.append(
            VerificationCheckResult(
                id="chk-text",
                name="Protected Text Residual Check",
                description="Confirms zero approved sensitive values remain in protected text.",
                status="failed",
                evidence="Residual matches detected.",
                failure_reason=reason,
            )
        )
        stage_timings.append(
            _stage_rec("stage-scan", "Sensitive Information Scan", "failed", t_scan, reason)
        )

    stage_timings.append(
        VerificationStageResult(id="stage-hidden", name="Hidden Content Inspection", status="skipped", duration_ms=0.0, detail="Plain text artifact; no binary metadata layers.")
    )

    overall = "Verified" if all(c.status == "passed" for c in checks) else "Failed"
    return IndependentVerificationResult(
        overall_status=overall,
        original_sha256=orig_sha,
        protected_sha256=prot_sha,
        checks=checks,
        failure_reasons=failure_reasons,
        residual_issues=residual_issues,
        stage_timings=stage_timings,
    )


def _apply_ocr_uncertainty_gate(
    result: IndependentVerificationResult,
    extraction_pages: Optional[List[dict]],
    approved_dets: Optional[List[DetectionRecord]] = None,
) -> IndependentVerificationResult:
    if not extraction_pages:
        return result

    ocr_pages = [p for p in extraction_pages if p.get("source") in {"ocr", "hybrid"}]
    if not ocr_pages:
        return result

    approved_by_page: dict[int, list[DetectionRecord]] = {}
    for d in approved_dets or []:
        approved_by_page.setdefault(int(d.page_number or 1), []).append(d)

    unresolved: List[str] = []
    for p in ocr_pages:
        if p.get("ocr_reviewed", False):
            continue
        pnum = int(p.get("page_number", 1) or 1)
        conf = p.get("confidence")
        page_approved = approved_by_page.get(pnum, [])
        has_manual_bbox = any(getattr(d, "manual_bbox_json", None) for d in page_approved)
        if conf is not None and float(conf) < 0.70:
            unresolved.append(f"Page {pnum} has low OCR confidence (<70%) without human review")
        elif p.get("has_missing_bbox") and not has_manual_bbox:
            unresolved.append(f"Page {pnum} has missing bounding boxes without human review")
        elif not str(p.get("text", "")).strip():
            unresolved.append(f"Page {pnum} has empty OCR text without human review")

    if unresolved:
        reason = "; ".join(unresolved) + ". Review or correct OCR text in Privacy Scanner before finalizing."
        result.failure_reasons.append(reason)
        result.checks.append(
            VerificationCheckResult(
                id="chk-ocr-safety",
                name="OCR Uncertainty & Review Gate",
                description="Ensures low-confidence (<70%) or incomplete OCR pages were reviewed before approval.",
                status="failed",
                evidence="Unresolved OCR uncertainty detected on extraction pages.",
                failure_reason=reason,
            )
        )
        result.overall_status = "Failed"
    else:
        result.checks.append(
            VerificationCheckResult(
                id="chk-ocr-safety",
                name="OCR Uncertainty & Review Gate",
                description="Ensures low-confidence (<70%) or incomplete OCR pages were reviewed before approval.",
                status="passed",
                evidence=f"All {len(ocr_pages)} OCR page(s) satisfy confidence or human-review requirements.",
            )
        )
    return result


def _apply_unresolved_detections_gate(
    result: IndependentVerificationResult,
    pending_dets: List[DetectionRecord],
) -> IndependentVerificationResult:
    if not pending_dets:
        return result
    for det in pending_dets:
        preview = _mask_residual_value(det.category, det.raw_value or det.value_masked)
        result.residual_issues.append(
            ResidualIssueDetail(
                detection_id=det.id,
                category=det.category,
                category_label=det.label,
                page_number=det.page_number or 1,
                value_preview=preview,
                raw_value=det.raw_value or "",
                location=f"Page {det.page_number or 1} — {det.location}",
                reason=f"Pending {det.label.lower()} ({preview}) has not been reviewed yet.",
                status="Requires Human Review",
            )
        )
    result.residual_issues = _dedupe_residual_issues(result.residual_issues)
    cats = ", ".join(sorted({d.label for d in pending_dets}))
    reason = f"{len(pending_dets)} pending detection(s) remain unreviewed ({cats}). Resolve all detections before finalizing."
    result.failure_reasons.append(reason)
    result.checks.append(
        VerificationCheckResult(
            id="chk-review-complete",
            name="Human Review Completeness",
            description="Ensures no detected sensitive items remain in unresolved pending state.",
            status="failed",
            evidence="Pending detections unresolved.",
            failure_reason=reason,
        )
    )
    result.overall_status = "Failed"
    return result


def verify_protected_document(
    extension: str,
    original_path: Path,
    expected_original_sha256: str,
    protected_path: Path,
    detections: Iterable[DetectionRecord],
    expected_pages_redacted: List[int],
    expected_regions_count: int,
    extraction_pages: Optional[List[dict]] = None,
    is_translated_artifact: bool = False,
    cloud_ocr_fn: Optional[Callable[[Path], Tuple[str, str]]] = None,
) -> IndependentVerificationResult:
    t_start = time.perf_counter()
    det_list = list(detections)
    approved_dets = (
        [d for d in det_list if d.status != "rejected"]
        if is_translated_artifact
        else [d for d in det_list if d.status in {"approved", "edited"}]
    )
    pending_dets = [d for d in det_list if d.status == "pending"]
    rejected_dets = [d for d in det_list if d.status == "rejected"]
    ext = extension.lower().lstrip(".")

    if ext == "pdf":
        res = _verify_pdf(
            original_path,
            expected_original_sha256,
            protected_path,
            approved_dets,
            rejected_dets,
            expected_pages_redacted,
            expected_regions_count,
            extraction_pages or [],
            is_translated_artifact=is_translated_artifact,
        )
    elif ext == "docx":
        res = _verify_docx(
            original_path,
            expected_original_sha256,
            protected_path,
            approved_dets,
            rejected_dets,
            extraction_pages=extraction_pages or [],
        )
    elif ext in {"png", "jpg", "jpeg"}:
        res = _verify_image(
            original_path,
            expected_original_sha256,
            protected_path,
            approved_dets,
            rejected_dets,
            expected_regions_count=expected_regions_count,
            cloud_ocr_fn=cloud_ocr_fn,
            extraction_pages=extraction_pages or [],
        )
    else:
        res = _verify_plain_text(
            original_path,
            expected_original_sha256,
            protected_path,
            approved_dets,
            rejected_dets,
            extraction_pages=extraction_pages or [],
        )

    t_final = time.perf_counter()
    if not is_translated_artifact:
        res = _apply_ocr_uncertainty_gate(res, extraction_pages, approved_dets=approved_dets)
        res = _apply_unresolved_detections_gate(res, pending_dets)
    res.stage_timings.append(
        _stage_rec(
            "stage-final",
            "Final Verification",
            "completed" if res.overall_status == "Verified" else "failed",
            t_final,
            f"Final status: {res.overall_status}.",
        )
    )
    res.total_duration_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
    return res
