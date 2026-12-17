from dataclasses import dataclass, field
import html
import logging
import math
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import httpx

from app.core.config import Settings, get_settings
from app.services.ocr.base import OcrLine

logger = logging.getLogger("zguard.sarvam")

_HTML_TAG_RE = re.compile(r"<[^>]+>")


class SarvamError(RuntimeError):
    """Base error for Sarvam Document AI operations."""


class SarvamConfigError(SarvamError):
    """Raised when SARVAM_API_KEY is missing or invalid."""


class SarvamAuthError(SarvamError):
    """Raised on 401/403 authentication failure from Sarvam."""


class SarvamRateLimitError(SarvamError):
    """Raised when rate-limited (429) after retries."""


class SarvamTimeoutError(SarvamError):
    """Raised when Sarvam API request or job polling times out."""


@dataclass
class SarvamPageExtraction:
    page_number: int
    text: str
    lines: List[OcrLine] = field(default_factory=list)
    average_confidence: Optional[float] = None
    needs_review: bool = False
    has_missing_bbox: bool = False
    warnings: List[str] = field(default_factory=list)
    language: Optional[str] = None


@dataclass
class SarvamDocumentExtraction:
    job_id: str
    status: str
    content_type: str
    pages: List[SarvamPageExtraction]
    warnings: List[str] = field(default_factory=list)


def _clean_block_text(raw_text: str, layout_tag: str = "") -> str:
    if not raw_text:
        return ""
    if layout_tag == "table" or bool(re.search(r"</?(?:table|tr|td|th)\b", raw_text, flags=re.IGNORECASE)):
        # Convert HTML table cells/rows into readable text while preserving content
        txt = re.sub(r"</t[dh]\s*>", " | ", raw_text, flags=re.IGNORECASE)
        txt = re.sub(r"</tr\s*>", "\n", txt, flags=re.IGNORECASE)
        txt = _HTML_TAG_RE.sub("", txt)
        txt = html.unescape(txt)
        lines = [re.sub(r"\s*\|\s*$", "", ln).strip() for ln in txt.splitlines()]
        return "\n".join(ln for ln in lines if ln)
    return raw_text.strip()


def map_sarvam_coordinates(
    coords: Any,
    src_width: Optional[float],
    src_height: Optional[float],
    target_width: float,
    target_height: float,
) -> Optional[List[List[float]]]:
    """
    Convert Sarvam block coordinates ({x1, y1, x2, y2} or [x1, y1, x2, y2])
    into Z-Guard's 4-point [[x1,y1],[x2,y1],[x2,y2],[x1,y2]] polygon in target pixel space.
    Returns None if coordinates are missing or malformed (never fabricates coordinates).
    """
    if coords is None:
        return None

    try:
        if isinstance(coords, dict):
            x1 = float(coords["x1"])
            y1 = float(coords["y1"])
            x2 = float(coords["x2"])
            y2 = float(coords["y2"])
        elif isinstance(coords, (list, tuple)) and len(coords) == 4:
            x1, y1, x2, y2 = (float(coords[0]), float(coords[1]), float(coords[2]), float(coords[3]))
        else:
            return None
    except (KeyError, TypeError, ValueError):
        return None

    if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
        return None
    if x1 < 0 or y1 < 0 or x2 <= x1 or y2 <= y1:
        return None
    if target_width <= 0 or target_height <= 0:
        return None

    # Normalized [0..1] coordinates
    if x2 <= 1.0 and y2 <= 1.0 and (not src_width or src_width <= 1.0):
        sx1 = x1 * target_width
        sy1 = y1 * target_height
        sx2 = x2 * target_width
        sy2 = y2 * target_height
    elif src_width and src_height and src_width > 0 and src_height > 0:
        scale_x = target_width / float(src_width)
        scale_y = target_height / float(src_height)
        sx1 = x1 * scale_x
        sy1 = y1 * scale_y
        sx2 = x2 * scale_x
        sy2 = y2 * scale_y
    else:
        return None

    # Clamp to target bounds
    sx1 = max(0.0, min(target_width, round(sx1, 2)))
    sy1 = max(0.0, min(target_height, round(sy1, 2)))
    sx2 = max(0.0, min(target_width, round(sx2, 2)))
    sy2 = max(0.0, min(target_height, round(sy2, 2)))

    if sx2 <= sx1 or sy2 <= sy1:
        return None

    return [[sx1, sy1], [sx2, sy1], [sx2, sy2], [sx1, sy2]]


class SarvamDocumentAiProvider:
    """
    Official Sarvam Document AI Parse API client.
    Submits parse job -> polls job status -> retrieves structured JSON results.
    """

    name = "sarvam_document_ai"

    def __init__(
        self,
        settings: Optional[Settings] = None,
        transport: Optional[httpx.BaseTransport] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ):
        self._explicit_settings = settings
        self._transport = transport
        self._sleep = sleep_fn

    def _get_settings(self) -> Settings:
        return self._explicit_settings or get_settings()

    def is_configured(self) -> bool:
        return self._get_settings().is_sarvam_configured

    def _build_client(self, settings: Settings) -> httpx.Client:
        return httpx.Client(
            base_url=settings.sarvam_base_url.rstrip("/"),
            timeout=settings.sarvam_timeout_seconds,
            transport=self._transport,
        )

    def _request_with_retry(
        self,
        client: httpx.Client,
        method: str,
        url: str,
        headers: Dict[str, str],
        max_retries: int = 2,
        **kwargs: Any,
    ) -> httpx.Response:
        attempt = 0
        while True:
            try:
                resp = client.request(method, url, headers=headers, **kwargs)
            except httpx.TimeoutException as exc:
                if attempt < max_retries:
                    attempt += 1
                    self._sleep(min(2.0, 0.5 * attempt))
                    continue
                raise SarvamTimeoutError("Sarvam Document AI request timed out.") from exc
            except httpx.HTTPError as exc:
                raise SarvamError(f"Sarvam Document AI network error: {type(exc).__name__}") from exc

            if resp.status_code in (401, 403):
                raise SarvamAuthError("Sarvam Document AI authentication failed (invalid or unauthorized key).")

            if resp.status_code == 429:
                if attempt < max_retries:
                    attempt += 1
                    self._sleep(min(3.0, 0.8 * attempt))
                    continue
                raise SarvamRateLimitError("Sarvam Document AI rate limit exceeded.")

            if resp.status_code >= 500 and attempt < max_retries:
                attempt += 1
                self._sleep(min(2.0, 0.5 * attempt))
                continue

            if resp.status_code >= 400:
                raise SarvamError(f"Sarvam Document AI returned HTTP {resp.status_code}.")

            return resp

    def parse_document(
        self,
        file_bytes: bytes,
        filename: str,
        mime_type: str,
        page_dimensions: Dict[int, Tuple[float, float]],
        language: str = "en-IN",
        content_type: str = "mixed",
    ) -> SarvamDocumentExtraction:
        settings = self._get_settings()
        if not settings.is_sarvam_configured:
            raise SarvamConfigError("SARVAM_API_KEY is not configured in backend environment.")

        # Never log api-subscription-key
        headers = {"api-subscription-key": settings.sarvam_api_key.strip()}
        doc_content_type = content_type if content_type in {"printed", "handwritten", "mixed"} else "mixed"

        with self._build_client(settings) as client:
            # 1. Submit Parse Job
            form_data = {
                "language": language,
                "output_format": "json",
                "content_type": doc_content_type,
            }
            files = {"file": (filename, file_bytes, mime_type or "application/octet-stream")}
            submit_resp = self._request_with_retry(
                client,
                "POST",
                "/doc-ai/v1/job/parse",
                headers=headers,
                data=form_data,
                files=files,
            )

            try:
                submit_json = submit_resp.json()
            except ValueError as exc:
                raise SarvamError("Sarvam Document AI returned malformed JSON on job submission.") from exc

            job_id = submit_json.get("job_id")
            if not job_id:
                raise SarvamError("Sarvam Document AI did not return a job_id.")

            logger.info("Submitted Sarvam Document AI job %s (content_type=%s)", job_id, doc_content_type)

            # 2. Poll Job Status
            terminal_status = str(submit_json.get("status", "pending")).lower()
            polls = 0
            while terminal_status not in {"completed", "partially_completed", "failed", "rejected"}:
                if polls >= settings.sarvam_max_polls:
                    raise SarvamTimeoutError(
                        f"Sarvam Document AI job {job_id} did not finish within polling limit."
                    )
                wait_s = (
                    min(0.5, settings.sarvam_poll_interval_seconds)
                    if polls < 3
                    else settings.sarvam_poll_interval_seconds
                )
                self._sleep(wait_s)
                polls += 1
                status_resp = self._request_with_retry(
                    client,
                    "GET",
                    f"/doc-ai/v1/job/{job_id}/status",
                    headers=headers,
                )
                try:
                    status_json = status_resp.json()
                except ValueError as exc:
                    raise SarvamError("Sarvam status endpoint returned malformed JSON.") from exc
                terminal_status = str(status_json.get("status", status_json.get("job_state", ""))).lower()

            if terminal_status in {"failed", "rejected"}:
                raise SarvamError(f"Sarvam Document AI job {job_id} ended with status '{terminal_status}'.")

            # 3. Fetch Structured JSON Results
            res_resp = self._request_with_retry(
                client,
                "GET",
                f"/doc-ai/v1/job/{job_id}/results",
                headers=headers,
            )
            try:
                raw_results = res_resp.json()
            except ValueError as exc:
                raise SarvamError("Sarvam results endpoint returned malformed JSON.") from exc

        return self._map_results_to_pages(
            job_id=str(job_id),
            terminal_status=terminal_status,
            content_type=doc_content_type,
            raw_results=raw_results,
            page_dimensions=page_dimensions,
        )

    def _map_results_to_pages(
        self,
        job_id: str,
        terminal_status: str,
        content_type: str,
        raw_results: Any,
        page_dimensions: Dict[int, Tuple[float, float]],
    ) -> SarvamDocumentExtraction:
        doc_warnings: List[str] = []
        doc_partial = terminal_status == "partially_completed"
        doc_language: Optional[str] = None
        raw_pages: List[dict] = []

        if isinstance(raw_results, list):
            raw_pages = raw_results
        elif isinstance(raw_results, dict):
            if isinstance(raw_results.get("documents"), list):
                for doc_entry in raw_results["documents"]:
                    if not isinstance(doc_entry, dict):
                        continue
                    if doc_entry.get("partial"):
                        doc_partial = True
                    doc_language = doc_language or doc_entry.get("language")
                    for w in doc_entry.get("warnings") or []:
                        doc_warnings.append(str(w))
                    doc_pages = doc_entry.get("pages")
                    if isinstance(doc_pages, list):
                        for p in doc_pages:
                            if isinstance(p, dict) and doc_entry.get("language") and not p.get("language"):
                                p = {**p, "language": doc_entry["language"]}
                            raw_pages.append(p)
            elif isinstance(raw_results.get("pages"), list):
                raw_pages = raw_results["pages"]
            elif isinstance(raw_results.get("results"), list):
                raw_pages = raw_results["results"]
            elif "blocks" in raw_results:
                raw_pages = [raw_results]
            else:
                raise SarvamError("Sarvam results payload missing 'documents', 'pages', or 'blocks'.")
        else:
            raise SarvamError("Sarvam results payload has unexpected type.")

        if not raw_pages:
            raise SarvamError("Sarvam Document AI returned zero pages.")

        mapped_pages: List[SarvamPageExtraction] = []
        if doc_partial:
            doc_warnings.append("Sarvam Document AI completed partially; manual review required.")

        for idx, p_obj in enumerate(raw_pages, start=1):
            if not isinstance(p_obj, dict):
                raise SarvamError("Sarvam page entry is malformed.")
            page_num = int(p_obj.get("page_num", idx))
            src_w = p_obj.get("image_width")
            src_h = p_obj.get("image_height")
            target_w, target_h = page_dimensions.get(
                page_num,
                (float(src_w or 1000.0), float(src_h or 1000.0)),
            )

            blocks = p_obj.get("blocks", [])
            if not isinstance(blocks, list):
                raise SarvamError(f"Sarvam page {page_num} 'blocks' is malformed.")

            sorted_blocks = sorted(
                [b for b in blocks if isinstance(b, dict)],
                key=lambda b: int(b.get("reading_order", 0) or 0),
            )

            ocr_lines: List[OcrLine] = []
            confs: List[float] = []
            page_warnings: List[str] = []
            missing_bbox_count = 0
            low_conf_count = 0

            if doc_partial:
                page_warnings.append("Sarvam returned partial extraction for this job.")

            for blk in sorted_blocks:
                layout_tag = str(blk.get("layout_tag", ""))
                cleaned_text = _clean_block_text(str(blk.get("text", "")), layout_tag=layout_tag)
                if not cleaned_text:
                    continue

                raw_coords = blk.get("coordinates") or blk.get("bbox")
                if raw_coords is not None:
                    bbox = map_sarvam_coordinates(
                        coords=raw_coords,
                        src_width=float(src_w) if src_w else None,
                        src_height=float(src_h) if src_h else None,
                        target_width=target_w,
                        target_height=target_h,
                    )
                elif blk.get("bbox_norm") is not None:
                    bbox = map_sarvam_coordinates(
                        coords=blk.get("bbox_norm"),
                        src_width=None,
                        src_height=None,
                        target_width=target_w,
                        target_height=target_h,
                    )
                else:
                    bbox = None

                if bbox is None:
                    missing_bbox_count += 1

                raw_conf = blk.get("confidence")
                conf_val: Optional[float] = None
                if isinstance(raw_conf, (int, float)) and math.isfinite(raw_conf):
                    conf_val = round(max(0.0, min(1.0, float(raw_conf))), 4)
                    confs.append(conf_val)
                    if conf_val < 0.70:
                        low_conf_count += 1

                ocr_lines.append(
                    OcrLine(
                        text=cleaned_text,
                        confidence=conf_val,
                        bbox=bbox,
                    )
                )

            if missing_bbox_count > 0:
                page_warnings.append(
                    f"{missing_bbox_count} text block(s) have missing or malformed bounding boxes; manual review required before redaction."
                )
            if low_conf_count > 0:
                page_warnings.append(
                    f"{low_conf_count} text block(s) below 70% confidence; manual review recommended."
                )
            if not ocr_lines:
                page_warnings.append("No readable text blocks extracted by Sarvam on this page.")

            avg_conf: Optional[float] = round(sum(confs) / len(confs), 4) if confs else None
            has_missing_bbox = missing_bbox_count > 0
            needs_review = (
                doc_partial
                or has_missing_bbox
                or low_conf_count > 0
                or (avg_conf is not None and avg_conf < 0.70)
                or content_type == "handwritten"
                or not ocr_lines
            )

            mapped_pages.append(
                SarvamPageExtraction(
                    page_number=page_num,
                    text="\n".join(ln.text for ln in ocr_lines),
                    lines=ocr_lines,
                    average_confidence=avg_conf,
                    needs_review=needs_review,
                    has_missing_bbox=has_missing_bbox,
                    warnings=page_warnings,
                    language=p_obj.get("language") or doc_language,
                )
            )
            doc_warnings.extend(f"Page {page_num}: {w}" for w in page_warnings)

        return SarvamDocumentExtraction(
            job_id=job_id,
            status=terminal_status,
            content_type=content_type,
            pages=mapped_pages,
            warnings=doc_warnings,
        )
