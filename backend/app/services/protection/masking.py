from dataclasses import dataclass
from typing import Iterable, List
from app.models.document import DetectionRecord


@dataclass
class MaskedPage:
    page_number: int
    text: str
    replacements_applied: int


def build_protected_pages(
    pages: list[dict],
    detections: Iterable[DetectionRecord],
    include_pending: bool = True,
    strict_placeholders: bool = False,
    include_rejected: bool = False,
) -> tuple[List[MaskedPage], int]:
    """
    Replace sensitive spans in extracted page text with safe placeholders.
    Approved and edited detections are always masked. Pending detections are masked
    when include_pending=True (default before AI/translation). Rejected false positives
    are never masked.
    """
    det_by_page: dict[int, list[DetectionRecord]] = {}
    for det in detections:
        if det.status == "rejected" and not include_rejected:
            continue
        if det.status == "pending" and not include_pending:
            continue
        det_by_page.setdefault(det.page_number, []).append(det)

    masked_pages: List[MaskedPage] = []
    total_replacements = 0

    for page in pages:
        page_num = int(page.get("page_number", 1))
        text = str(page.get("text", ""))
        page_dets = sorted(
            det_by_page.get(page_num, []),
            key=lambda d: d.start_offset,
            reverse=True,
        )

        count = 0
        for det in page_dets:
            if strict_placeholders:
                rep = (det.edited_replacement or "").strip()
                if rep.startswith("[") and rep.endswith("]") and " " not in rep:
                    placeholder = rep
                else:
                    placeholder = f"[REDACTED_{det.category.upper()}]"
            else:
                placeholder = det.edited_replacement or f"[REDACTED_{det.category.upper()}]"
            start, end = det.start_offset, det.end_offset
            if 0 <= start < end <= len(text):
                text = f"{text[:start]}{placeholder}{text[end:]}"
                count += 1
            elif det.raw_value and det.raw_value in text:
                text = text.replace(det.raw_value, placeholder)
                count += 1

        total_replacements += count
        masked_pages.append(
            MaskedPage(page_number=page_num, text=text, replacements_applied=count)
        )

    return masked_pages, total_replacements
