from dataclasses import dataclass
import re
from typing import List, Optional, Set

from app.services.scanner.validators import (
    luhn_validate,
    mask_sensitive_value,
    verhoeff_validate,
)


@dataclass
class ScanMatch:
    category: str
    label: str
    value_masked: str
    raw_value: str
    page_number: int
    start_offset: int
    end_offset: int
    location: str
    confidence: float
    risk_level: str  # "critical" | "high" | "medium" | "low"
    detection_method: str
    needs_review: bool


_AADHAAR_CONTEXT_RE = re.compile(r"(aadhaar|aadhar|uidai|uid|ஆதார்)", re.IGNORECASE)
_BANK_CONTEXT_RE = re.compile(
    r"(account\s*(?:no|number|#)?|a/c|acct|bank|savings|current|iban|வங்கி\s*கணக்கு|கணக்கு\s*எண்)",
    re.IGNORECASE,
)
_PASSPORT_CONTEXT_RE = re.compile(r"(passport|பாஸ்போர்ட்|கடவுச்சீட்டு)", re.IGNORECASE)
_DL_CONTEXT_RE = re.compile(
    r"(driving\s*licen[cs]e|dl\s*(?:no|number)?|ஓட்டுநர்\s*உரிமம்)", re.IGNORECASE
)
_PHONE_CONTEXT_RE = re.compile(
    r"(phone|mobile|mob|tel|contact|call|whatsapp|தொலைபேசி|கைபேசி|செல்|போன்)",
    re.IGNORECASE,
)
_ADDR_CUE_RE = re.compile(
    r"(street|st\.|road|rd\.|lane|avenue|ave|nagar|sector|block|flat|plot|house|apartment|apt|pin\s*(?:code)?|pincode|தெரு|சாலை|நகர்|மாவட்டம்|வட்டம்|தமிழ்நாடு|சென்னை)",
    re.IGNORECASE,
)
_REDACTED_TOKEN_RE = re.compile(r"^\[.*REDACTED.*\]$|^\[[^\]]+\]$", re.IGNORECASE)

_PAN_ENTITY_TYPES = set("PCHABGJLFT")


def _context_window(text: str, start: int, end: int, radius: int = 60) -> str:
    return text[max(0, start - radius) : min(len(text), end + radius)]


def _same_line(text: str, start: int, end: int) -> str:
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end == -1:
        line_end = len(text)
    return text[line_start:line_end]


def _nearby_label_context(text: str, start: int, end: int) -> str:
    """Return current line plus the immediately preceding line if it looks like a field label."""
    line_start = text.rfind("\n", 0, start) + 1
    same = _same_line(text, start, end)
    if line_start <= 1:
        return same
    prev_end = line_start - 1
    prev_start = text.rfind("\n", 0, prev_end) + 1
    prev_line = text[prev_start:prev_end].strip()
    if prev_line and (prev_line.endswith(":") or len(prev_line) <= 35):
        return f"{prev_line} {same}"
    return same


def _same_line_before(text: str, start: int, max_chars: int = 45) -> str:
    line_start = text.rfind("\n", 0, start) + 1
    return text[max(line_start, start - max_chars) : start]


def scan_page_text(
    text: str,
    page_number: int,
    enabled_categories: Optional[Set[str]] = None,
    min_confidence: float = 0.0,
) -> List[ScanMatch]:
    """
    Scan extracted page text for sensitive information using deterministic patterns,
    checksum validation, and contextual checks.
    """
    if not text.strip():
        return []

    matches: List[ScanMatch] = []
    occupied_spans: List[tuple[int, int]] = []

    def _overlaps(s: int, e: int) -> bool:
        return any(not (e <= os or s >= oe) for os, oe in occupied_spans)

    def _add(
        category: str,
        label: str,
        raw: str,
        start: int,
        end: int,
        confidence: float,
        risk_level: str,
        method: str,
        needs_review: bool,
    ) -> None:
        if enabled_categories is not None and category not in enabled_categories:
            return
        if confidence < min_confidence:
            return
        if _overlaps(start, end):
            return
        occupied_spans.append((start, end))
        matches.append(
            ScanMatch(
                category=category,
                label=label,
                value_masked=mask_sensitive_value(raw),
                raw_value=raw,
                page_number=page_number,
                start_offset=start,
                end_offset=end,
                location=f"Page {page_number}, chars {start}-{end}",
                confidence=round(confidence, 2),
                risk_level=risk_level,
                detection_method=method,
                needs_review=needs_review,
            )
        )

    # 1. Secrets & Private Keys (highest priority)
    private_key_re = re.compile(
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----"
    )
    for m in private_key_re.finditer(text):
        _add(
            "credential",
            "Private Key Header",
            m.group(0),
            m.start(),
            m.end(),
            0.99,
            "critical",
            "regex",
            False,
        )

    api_key_re = re.compile(
        r"\b(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{35})\b"
    )
    for m in api_key_re.finditer(text):
        _add(
            "credential",
            "API Key / Access Token",
            m.group(0),
            m.start(),
            m.end(),
            0.97,
            "critical",
            "regex",
            False,
        )

    bearer_re = re.compile(r"\bBearer\s+([A-Za-z0-9\-._~+/]{16,}=*)\b")
    for m in bearer_re.finditer(text):
        _add(
            "credential",
            "Bearer Access Token",
            m.group(0),
            m.start(),
            m.end(),
            0.94,
            "critical",
            "regex",
            False,
        )

    kv_secret_re = re.compile(
        r"\b(password|passwd|pwd|api_key|apikey|access_token|secret_key|client_secret)[ \t]*[:=][ \t]*([^\s,;\"']{4,})",
        re.IGNORECASE,
    )
    for m in kv_secret_re.finditer(text):
        val = m.group(2)
        stripped_val = val.strip("[](){}<>")
        if (
            _REDACTED_TOKEN_RE.match(val)
            or "redacted" in val.lower()
            or (len(stripped_val) >= 3 and len(set(stripped_val.lower())) <= 2)
        ):
            continue
        _add(
            "credential",
            f"Credential ({m.group(1)})",
            val,
            m.start(2),
            m.end(2),
            0.91,
            "critical",
            "regex+context",
            False,
        )

    # 2. Aadhaar (12 digits, Verhoeff validated or explicit Aadhaar context in English/Tamil)
    aadhaar_re = re.compile(r"(?<![A-Za-z0-9])(\d{4}[\s.\-]?\d{4}[\s.\-]?\d{4})(?![A-Za-z0-9])")
    for m in aadhaar_re.finditer(text):
        digits = re.sub(r"\D", "", m.group(1))
        if len(digits) != 12:
            continue
        is_verhoeff = digits[0] in "23456789" and verhoeff_validate(digits)
        has_ctx = bool(_AADHAAR_CONTEXT_RE.search(_nearby_label_context(text, m.start(), m.end())))
        if is_verhoeff and has_ctx:
            _add(
                "aadhaar",
                "Aadhaar Number",
                m.group(1),
                m.start(1),
                m.end(1),
                0.96,
                "critical",
                "regex+verhoeff+context",
                False,
            )
        elif is_verhoeff:
            _add(
                "aadhaar",
                "Aadhaar Candidate (Verhoeff Valid)",
                m.group(1),
                m.start(1),
                m.end(1),
                0.76,
                "high",
                "regex+verhoeff",
                True,
            )
        elif has_ctx:
            _add(
                "aadhaar",
                "Aadhaar Candidate (Needs Review)",
                m.group(1),
                m.start(1),
                m.end(1),
                0.45,
                "high",
                "regex+context",
                True,
            )

    # 3. Payment Cards (13-19 digits, Luhn validated)
    card_re = re.compile(r"(?<![A-Za-z0-9])(\d{4}[\s-]?\d{4}[\s-]?\d{4}[\s-]?\d{1,7})(?![A-Za-z0-9])")
    for m in card_re.finditer(text):
        digits = re.sub(r"\D", "", m.group(1))
        if luhn_validate(digits):
            _add(
                "card",
                "Payment Card Number",
                m.group(1),
                m.start(1),
                m.end(1),
                0.93,
                "critical",
                "regex+luhn",
                False,
            )

    # 4. PAN (ABCDE1234F, 4th char entity check)
    pan_re = re.compile(r"(?<![A-Za-z0-9])([A-Z]{3}[PCHABGJLFT][A-Z]\d{4}[A-Z])(?![A-Za-z0-9])")
    for m in pan_re.finditer(text):
        if m.group(1)[3] in _PAN_ENTITY_TYPES:
            _add(
                "pan",
                "PAN Number",
                m.group(1),
                m.start(1),
                m.end(1),
                0.95,
                "high",
                "regex+format",
                False,
            )

    # 5. IFSC Code
    ifsc_re = re.compile(r"(?<![A-Za-z0-9])([A-Z]{4}0[A-Z0-9]{6})(?![A-Za-z0-9])")
    for m in ifsc_re.finditer(text):
        _add(
            "ifsc",
            "IFSC Code",
            m.group(1),
            m.start(1),
            m.end(1),
            0.94,
            "medium",
            "regex+format",
            False,
        )

    # 6. Indian / International Passport (requires explicit English/Tamil Passport cue)
    passport_re = re.compile(
        r"(?<![A-Za-z0-9])([A-PR-WY][0-9]{2}[\s-]?[0-9]{5}|[A-Z]{1,2}[\s-]?[0-9]{6,8})(?![A-Za-z0-9])"
    )
    for m in passport_re.finditer(text):
        if _PASSPORT_CONTEXT_RE.search(_nearby_label_context(text, m.start(), m.end())):
            _add(
                "passport",
                "Passport Number",
                m.group(1),
                m.start(1),
                m.end(1),
                0.88,
                "high",
                "regex+context",
                True,
            )

    # Driving Licence (uppercase state code + digits, context required)
    dl_re = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2}[\s-]?[0-9]{2}[\s-]?[0-9]{4}[\s-]?[0-9]{7})(?![A-Za-z0-9])")
    for m in dl_re.finditer(text):
        if _DL_CONTEXT_RE.search(_nearby_label_context(text, m.start(), m.end())):
            _add(
                "driving_licence",
                "Driving Licence Number",
                m.group(1),
                m.start(1),
                m.end(1),
                0.88,
                "high",
                "regex+context",
                True,
            )

    # 7. Email Addresses
    email_re = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
    for m in email_re.finditer(text):
        _add(
            "email",
            "Email Address",
            m.group(1),
            m.start(1),
            m.end(1),
            0.96,
            "medium",
            "regex",
            False,
        )

    # 8. Phone Numbers (Indian +91/0 or 10-digit mobile in 5-5, 3-3-4, 4-3-3, or continuous formats)
    phone_re = re.compile(
        r"(?<![A-Za-z0-9])((?:(?:\+91|0)[\s\-]?)?[6-9](?:[\s\-]?\d){9})(?![A-Za-z0-9])"
    )
    for m in phone_re.finditer(text):
        full = m.group(1).strip()
        has_prefix = full.startswith("+91") or full.startswith("0")
        has_ctx = bool(_PHONE_CONTEXT_RE.search(_nearby_label_context(text, m.start(), m.end())))
        if has_prefix or has_ctx:
            _add(
                "phone",
                "Phone Number",
                full,
                m.start(1),
                m.end(1),
                0.91 if has_prefix else 0.82,
                "medium",
                "regex+context" if has_ctx else "regex+prefix",
                not has_prefix,
            )

    # 9. Bank Account Numbers (9-18 digits ONLY with explicit bank/account context)
    bank_re = re.compile(r"(?<![A-Za-z0-9])(\d{9,18})(?![A-Za-z0-9])")
    for m in bank_re.finditer(text):
        if _BANK_CONTEXT_RE.search(_same_line_before(text, m.start())):
            _add(
                "bank_account",
                "Bank Account Candidate",
                m.group(1),
                m.start(1),
                m.end(1),
                0.80,
                "high",
                "regex+context",
                True,
            )

    # 10. Physical Addresses (English & Tamil explicit label OR street/PIN heuristic; same line only after ':')
    address_re = re.compile(
        r"(?:Permanent\s+Address|Present\s+Address|Address|Addr|Location|நிரந்தர\s*முகவரி|முகவரி)[ \t]*[:\-][ \t]*([^\n]{5,160})",
        re.IGNORECASE,
    )
    for m in address_re.finditer(text):
        addr_val = m.group(1).strip()
        if _REDACTED_TOKEN_RE.match(addr_val) or "redacted" in addr_val.lower():
            continue
        _add(
            "address",
            "Physical Address",
            addr_val,
            m.start(1),
            m.end(1),
            0.78,
            "medium",
            "contextual_heuristic",
            True,
        )

    pin_line_re = re.compile(r"([^\n|]{8,140}\b[1-9]\d{5}\b[^\n|]{0,30})")
    for m in pin_line_re.finditer(text):
        line_txt = m.group(1).strip()
        if _ADDR_CUE_RE.search(line_txt):
            _add(
                "address",
                "Physical Address (PIN Heuristic)",
                line_txt,
                m.start(1),
                m.end(1),
                0.70,
                "medium",
                "contextual_heuristic",
                True,
            )

    # Person Names (English & Tamil labels + single/multi-word names; same line only after ':')
    name_re = re.compile(
        r"(?<!Bank\s)(?<!Branch\s)(?<!Company\s)(?<!Project\s)(?<!Document\s)(?:Applicant\s+Name|Employee\s+Name|Customer\s+Name|Full\s+Name|Holder\s+Name|Account\s+Holder|Recipient\s+Name|Patient\s+Name|Father(?:'s)?\s+Name|Mother(?:'s)?\s+Name|Spouse\s+Name|\bName|முழுப்\s*பெயர்|விண்ணப்பதாரர்\s*பெயர்|பயனாளர்\s*பெயர்|தந்தை\s*பெயர்|பெயர்)[ \t]*[:\-][ \t]*([^\n,;]{2,80})",
        re.IGNORECASE,
    )
    for m in name_re.finditer(text):
        cand = m.group(1).strip()
        # Trim trailing secondary field labels on the same line if present
        cand = re.split(
            r"\s+(?:Aadhaar|Aadhar|PAN|Phone|Mobile|Email|Address|Passport|DOB|Age|Gender|பெயர்|முகவரி|தொலைபேசி)\b",
            cand,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0].strip()
        if not cand or len(cand) < 2 or not re.search(r"[A-Za-z\u0B80-\u0BFF]", cand):
            continue
        if _REDACTED_TOKEN_RE.match(cand) or "redacted" in cand.lower():
            continue
        if re.search(r"\b(?:Bank|Limited|Ltd|Inc|Corp|Hospital|Company)\b", cand, re.IGNORECASE):
            continue
        # Reject pure digits or obvious placeholders
        if re.fullmatch(r"[\d\s\-_/]+", cand):
            continue
        _add(
            "person_name",
            "Person Name",
            cand,
            m.start(1),
            m.start(1) + len(cand),
            0.74,
            "low",
            "contextual_heuristic",
            True,
        )

    # 11. Business Confidential Information
    biz_re = re.compile(
        r"\b(STRICTLY CONFIDENTIAL|INTERNAL USE ONLY|PROPRIETARY AND CONFIDENTIAL|TRADE SECRET|BOARD CONFIDENTIAL)\b",
        re.IGNORECASE,
    )
    for m in biz_re.finditer(text):
        _add(
            "business_confidential",
            "Confidentiality Classification",
            m.group(1),
            m.start(1),
            m.end(1),
            0.90,
            "high",
            "regex+keyword",
            False,
        )

    return matches
