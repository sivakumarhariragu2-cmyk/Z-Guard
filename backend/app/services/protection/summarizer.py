from dataclasses import dataclass
import re
from typing import Iterable, List

from app.models.document import DetectionRecord
from app.services.protection.masking import MaskedPage


@dataclass
class DocumentSummaryResult:
    short_summary: str
    detailed_summary: str
    important_points: List[str]
    key_dates_and_entities: List[str]
    confidentiality_warnings: List[str]
    placeholders_preserved: int


_DATE_RE = re.compile(
    r"\b(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4})\b",
    re.IGNORECASE,
)

_NOISE_LINE_RE = re.compile(
    r"^(?:---\s*Page\s+\d+\s*---|STRICTLY CONFIDENTIAL|INTERNAL USE ONLY|PROPRIETARY.*|TRADE SECRET|BOARD CONFIDENTIAL|CONFIDENTIAL)$",
    re.IGNORECASE,
)


def _is_meaningful_sentence(text: str) -> bool:
    stripped = text.strip()
    if len(stripped) < 15:
        return False
    if _NOISE_LINE_RE.match(stripped):
        return False
    # Avoid short all-caps headers/watermarks dominating summaries
    words = stripped.split()
    if len(words) <= 4 and stripped.isupper():
        return False
    return True


def summarize_protected_pages(
    masked_pages: List[MaskedPage],
    detections: Iterable[DetectionRecord],
) -> DocumentSummaryResult:
    """
    Deterministic extractive summarizer operating strictly on extracted & masked text.
    Prioritizes meaningful content sentences over titles/watermarks and preserves page refs.
    """
    det_list = list(detections)
    total_placeholders = sum(p.replacements_applied for p in masked_pages)

    non_empty_pages = [p for p in masked_pages if p.text.strip()]
    if not non_empty_pages:
        return DocumentSummaryResult(
            short_summary="No extractable text is available in this document.",
            detailed_summary="Extraction returned empty text; no summary can be generated.",
            important_points=[],
            key_dates_and_entities=[],
            confidentiality_warnings=[],
            placeholders_preserved=total_placeholders,
        )

    meaningful_refs: List[tuple[int, str]] = []
    fallback_refs: List[tuple[int, str]] = []
    dates_found: set[str] = set()

    for page in non_empty_pages:
        for d_match in _DATE_RE.finditer(page.text):
            dates_found.add(f"{d_match.group(0)} [Page {page.page_number}]")

        raw_parts = re.split(r"(?<=[.!?])\s+|\n+", page.text)
        for part in raw_parts:
            cleaned = part.strip()
            if not cleaned:
                continue
            if _is_meaningful_sentence(cleaned):
                meaningful_refs.append((page.page_number, cleaned))
            elif len(cleaned) >= 8 and not _NOISE_LINE_RE.match(cleaned):
                fallback_refs.append((page.page_number, cleaned))

    chosen = meaningful_refs if meaningful_refs else fallback_refs
    if not chosen:
        chosen = [(p.page_number, p.text.strip()) for p in non_empty_pages]

    # Rank longer, informative sentences higher while preserving page order among top picks
    top_scored = sorted(
        enumerate(chosen),
        key=lambda item: (len(item[1][1].split()), -item[0]),
        reverse=True,
    )
    top_indices = sorted(idx for idx, _ in top_scored[:5])
    ranked_sentences = [chosen[idx] for idx in top_indices]

    short_summary = " ".join(f"[Page {pg}] {txt}" for pg, txt in ranked_sentences[:2])
    detailed_summary = "\n".join(f"[Page {pg}] {txt}" for pg, txt in chosen[:8])
    important_points = [f"[Page {pg}] {txt}" for pg, txt in ranked_sentences[:5]]

    entity_counts: dict[str, int] = {}
    for d in det_list:
        if d.status != "rejected":
            entity_counts[d.category] = entity_counts.get(d.category, 0) + 1

    key_dates_and_entities = sorted(dates_found)
    for cat, cnt in sorted(entity_counts.items()):
        key_dates_and_entities.append(f"Protected {cat}: {cnt} occurrence(s)")

    warnings: List[str] = []
    high_risk = [
        d for d in det_list if d.status != "rejected" and d.risk_level in {"critical", "high"}
    ]
    if high_risk:
        warnings.append(
            f"Contains {len(high_risk)} high/critical sensitivity item(s); masked before summarization."
        )
    unreviewed = [d for d in det_list if d.status == "pending"]
    if unreviewed:
        warnings.append(f"{len(unreviewed)} detection(s) are still pending human review.")

    return DocumentSummaryResult(
        short_summary=short_summary,
        detailed_summary=detailed_summary,
        important_points=important_points,
        key_dates_and_entities=key_dates_and_entities,
        confidentiality_warnings=warnings,
        placeholders_preserved=total_placeholders,
    )
