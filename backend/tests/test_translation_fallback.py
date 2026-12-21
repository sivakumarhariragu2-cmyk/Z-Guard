import re
from pathlib import Path
from unittest.mock import patch

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app
from app.services.protection.masking import MaskedPage
from app.services.protection.translator import (
    AutoProtectedTranslationProvider,
    LocalProtectedTranslationProvider,
    MyMemoryTranslationProvider,
    SarvamTranslationProvider,
    TranslationNotConfiguredError,
    _split_text_chunks,
)


@pytest.fixture()
def client(tmp_path: Path):
    db_path = tmp_path / "test_tr_fallback.db"
    storage_path = tmp_path / "storage"
    test_settings = Settings(
        database_url=f"sqlite:///{db_path}",
        storage_dir=str(storage_path),
        allow_model_download=False,
        enable_external_translation_fallback=True,
        sarvam_api_key="",
    )

    engine = create_engine(
        test_settings.database_url, connect_args={"check_same_thread": False}, future=True
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
    Base.metadata.create_all(bind=engine)

    app = create_app()

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings

    with TestClient(app) as test_client:
        yield test_client, storage_path

    engine.dispose()


def _create_pdf(pages: list[str]) -> bytes:
    pdf = pymupdf.open()
    for txt in pages:
        p = pdf.new_page()
        p.insert_text((50, 72), txt)
    data = pdf.tobytes()
    pdf.close()
    return data


def _mock_mymemory_response(status_code: int, payload: dict):
    return httpx.Response(status_code=status_code, json=payload)


def test_provider_selection_prefers_marian_when_available_and_falls_back_when_unavailable():
    auto = AutoProtectedTranslationProvider()

    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=True):
        selected = auto.active_provider()
        assert selected.name == "marian_offline_en_ta"
        assert auto.uses_external_fallback() is False

    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
         patch.object(SarvamTranslationProvider, "is_configured", return_value=True):
        selected = auto.active_provider()
        assert selected.name == "sarvam_mayura_en_ta"
        assert auto.uses_external_fallback() is True

    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
         patch.object(SarvamTranslationProvider, "is_configured", return_value=False), \
         patch.object(MyMemoryTranslationProvider, "is_configured", return_value=True):
        selected = auto.active_provider()
        assert selected.name == "mymemory_free_en_ta"
        assert auto.uses_external_fallback() is True

    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
         patch.object(SarvamTranslationProvider, "is_configured", return_value=False), \
         patch.object(MyMemoryTranslationProvider, "is_configured", return_value=False):
        with pytest.raises(TranslationNotConfiguredError):
            auto.active_provider()


def test_mymemory_fallback_en_to_ta_ta_to_en_placeholders_and_no_raw_pii(client):
    tc, _ = client
    pdf_bytes = _create_pdf(
        [
            "Employee Email: alice@example.com\nThe security report is ready for review.",
            "PAN ABCPE1234F must be protected.",
        ]
    )
    up = tc.post("/api/v1/documents/upload", files={"file": ("doc.pdf", pdf_bytes, "application/pdf")})
    doc_id = up.json()["document"]["id"]
    tc.post(f"/api/v1/documents/{doc_id}/extract")
    tc.post(f"/api/v1/documents/{doc_id}/scan", json={})

    sent_queries: list[tuple[str, str]] = []

    def fake_get(self, url, params=None, **kwargs):
        q = (params or {}).get("q", "")
        lp = (params or {}).get("langpair", "")
        sent_queries.append((lp, q))
        if lp == "en|ta":
            return _mock_mymemory_response(
                200,
                {"responseStatus": 200, "responseData": {"translatedText": "பாதுகாப்பு அறிக்கை தயாராக உள்ளது."}},
            )
        return _mock_mymemory_response(
            200,
            {"responseStatus": 200, "responseData": {"translatedText": "The security report is ready."}},
        )

    # Simulate Render: MarianMT unavailable -> MyMemory fallback active, even if mask_before_processing=False
    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
         patch.object(LocalProtectedTranslationProvider, "_get_model", side_effect=AssertionError("Must not load MarianMT")), \
         patch.object(httpx.Client, "get", fake_get):
        tr = tc.post(
            f"/api/v1/documents/{doc_id}/translate",
            json={"target_language": "ta", "mask_before_processing": False},
        )
        assert tr.status_code == 200, tr.text
        data = tr.json()
        assert data["provider"] == "mymemory_free_en_ta"
        assert data["target_language"] == "ta"
        assert "[REDACTED_EMAIL]" in data["full_translated_text"]
        assert "[REDACTED_PAN]" in data["full_translated_text"]
        assert "alice@example.com" not in data["full_translated_text"]
        assert "ABCPE1234F" not in data["full_translated_text"]
        assert re.search(r"[\u0B80-\u0BFF]", data["full_translated_text"])

    # Verify ZERO original PII was ever sent to MyMemory
    assert sent_queries
    for lp, q in sent_queries:
        assert lp == "en|ta"
        assert "alice@example.com" not in q
        assert "ABCPE1234F" not in q
        assert "[REDACTED_" not in q  # Placeholders stay local and are never sent to MyMemory

    # Test Tamil -> English via MyMemory
    sent_ta_en: list[tuple[str, str]] = []

    def fake_get_ta_en(self, url, params=None, **kwargs):
        q = (params or {}).get("q", "")
        lp = (params or {}).get("langpair", "")
        sent_ta_en.append((lp, q))
        return _mock_mymemory_response(
            200,
            {"responseStatus": 200, "responseData": {"translatedText": "Employee document is protected."}},
        )

    provider = MyMemoryTranslationProvider()
    with patch.object(httpx.Client, "get", fake_get_ta_en):
        res = provider.translate_pages(
            [MaskedPage(page_number=1, text="பணியாளர் [REDACTED_EMAIL] ஆவணம் பாதுகாக்கப்பட்டது.", replacements_applied=1)],
            target_language="en",
        )
    assert res.provider == "mymemory_free_en_ta"
    assert res.target_language == "en"
    assert "[REDACTED_EMAIL]" in res.full_translated_text
    assert "Employee document is protected." in res.full_translated_text
    assert all(lp == "ta|en" for lp, _ in sent_ta_en)


def test_long_document_chunking_preserves_order_and_utf8_bounds():
    long_text = " ".join(
        [f"Sentence number {i} contains safe audit commentary for compliance review." for i in range(1, 25)]
    )
    chunks = _split_text_chunks(long_text, max_utf8_bytes=380)
    assert len(chunks) >= 4
    assert all(len(c.encode("utf-8")) <= 380 for c in chunks)

    calls: list[str] = []

    def fake_get(self, url, params=None, **kwargs):
        q = (params or {}).get("q", "")
        calls.append(q)
        return _mock_mymemory_response(
            200,
            {"responseStatus": 200, "responseData": {"translatedText": f"மொழிபெயர்ப்பு ({len(calls)})"}},
        )

    provider = MyMemoryTranslationProvider()
    with patch.object(httpx.Client, "get", fake_get):
        res = provider.translate_pages(
            [MaskedPage(page_number=1, text=f"{long_text} [REDACTED_EMAIL]", replacements_applied=1)],
            target_language="ta",
        )
    assert len(calls) == len(chunks)
    assert "[REDACTED_EMAIL]" in res.full_translated_text
    assert "மொழிபெயர்ப்பு (1)" in res.full_translated_text
    assert f"மொழிபெயர்ப்பு ({len(chunks)})" in res.full_translated_text


def test_mymemory_error_handling_quota_timeout_network_and_incomplete(client):
    tc, _ = client
    pdf_bytes = _create_pdf(["Confidential report for alice@example.com review."])
    up = tc.post("/api/v1/documents/upload", files={"file": ("err.pdf", pdf_bytes, "application/pdf")})
    doc_id = up.json()["document"]["id"]
    tc.post(f"/api/v1/documents/{doc_id}/extract")
    tc.post(f"/api/v1/documents/{doc_id}/scan", json={})

    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False):
        # 1. Quota exceeded (429 / MYMEMORY WARNING)
        with patch.object(
            httpx.Client,
            "get",
            return_value=_mock_mymemory_response(
                200,
                {
                    "responseStatus": 429,
                    "responseDetails": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY.",
                    "responseData": {"translatedText": "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS"},
                },
            ),
        ):
            r = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
            assert r.status_code == 429
            assert "quota" in r.json()["detail"].lower()

        # 2. Timeout
        with patch.object(httpx.Client, "get", side_effect=httpx.ReadTimeout("timed out")):
            r = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
            assert r.status_code == 504
            assert "timed out" in r.json()["detail"].lower()

        # 3. Network unavailable
        with patch.object(httpx.Client, "get", side_effect=httpx.ConnectError("dns fail")):
            r = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
            assert r.status_code == 503
            assert "network" in r.json()["detail"].lower()

        # 4. Provider unavailable (503)
        with patch.object(httpx.Client, "get", return_value=_mock_mymemory_response(503, {})):
            r = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
            assert r.status_code == 503
            assert "unavailable" in r.json()["detail"].lower()

        # 5. Unsupported language
        r = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "fr"})
        assert r.status_code == 400
        assert "unsupported" in r.json()["detail"].lower()

        # 6. Incomplete / unchanged English returned as Tamil must fail (never fake success)
        with patch.object(
            httpx.Client,
            "get",
            return_value=_mock_mymemory_response(
                200,
                {"responseStatus": 200, "responseData": {"translatedText": "Confidential report for review."}},
            ),
        ):
            r = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
            assert r.status_code == 502
            assert "incomplete" in r.json()["detail"].lower() or "unchanged" in r.json()["detail"].lower()


def test_mymemory_translated_pdf_and_independent_verification_both_artifacts(client):
    tc, _ = client
    pdf_bytes = _create_pdf(["Email: alice@example.com\nSecurity clearance approved for audit."])
    up = tc.post("/api/v1/documents/upload", files={"file": ("both.pdf", pdf_bytes, "application/pdf")})
    doc_id = up.json()["document"]["id"]
    tc.post(f"/api/v1/documents/{doc_id}/extract")
    dets = tc.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    for d in dets:
        tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"})

    # 1. Redact & verify original-language PDF
    assert tc.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True}).status_code == 200
    ver_orig = tc.post(f"/api/v1/documents/{doc_id}/verify?variant=original").json()
    assert ver_orig["status"] == "Verified", ver_orig

    # 2. Translate via MyMemory fallback, generate translated PDF, verify independently
    def fake_ta(self, url, params=None, **kwargs):
        return _mock_mymemory_response(
            200,
            {"responseStatus": 200, "responseData": {"translatedText": "தணிக்கைக்கான பாதுகாப்பு அனுமதி வழங்கப்பட்டது."}},
        )

    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
         patch.object(httpx.Client, "get", fake_ta):
        tr = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
        assert tr.status_code == 200, tr.text

    tr_red = tc.post(f"/api/v1/documents/{doc_id}/redact?variant=translated", json={"strip_metadata": True})
    assert tr_red.status_code == 200, tr_red.text

    ver_tr = tc.post(f"/api/v1/documents/{doc_id}/verify?variant=translated").json()
    assert ver_tr["status"] == "Verified", ver_tr
    assert ver_tr["protected_sha256"] != ver_orig["protected_sha256"]

    dl_tr = tc.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=translated")
    assert dl_tr.status_code == 200
    assert dl_tr.headers["content-type"].startswith("application/pdf")
    tr_pdf = pymupdf.open(stream=dl_tr.content, filetype="pdf")
    tr_text = tr_pdf.load_page(0).get_text("text")
    tr_pdf.close()
    assert "alice@example.com" not in tr_text
    assert re.search(r"[\u0B80-\u0BFF]", tr_text)


def test_security_hardening_unscanned_doc_edited_values_logging_and_oversize_cap(client):
    import logging

    tc, _ = client
    assert logging.getLogger("httpx").level >= logging.WARNING

    # 1. Unscanned document (upload -> extract -> translate without /scan) must STILL mask PII externally
    pdf_bytes = _create_pdf(["Email: secret.unscanned@example.com\nPhone: 9876543210\nAudit report ready."])
    up = tc.post("/api/v1/documents/upload", files={"file": ("unscanned.pdf", pdf_bytes, "application/pdf")})
    doc_id = up.json()["document"]["id"]
    tc.post(f"/api/v1/documents/{doc_id}/extract")

    outbound_queries: list[str] = []

    def fake_get(self, url, params=None, **kwargs):
        outbound_queries.append((params or {}).get("q", ""))
        return _mock_mymemory_response(
            200,
            {"responseStatus": 200, "responseData": {"translatedText": "தணிக்கை அறிக்கை தயாராக உள்ளது."}},
        )

    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
         patch.object(httpx.Client, "get", fake_get):
        r = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
        assert r.status_code == 200, r.text
        assert "[REDACTED_EMAIL]" in r.json()["full_translated_text"]

    assert outbound_queries
    for q in outbound_queries:
        assert "secret.unscanned@example.com" not in q
        assert "9876543210" not in q

    # 2. Edited replacement text (e.g. hariXX@gmail.com) must NOT leak to external provider
    dets = tc.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    email_det = next(d for d in dets if d["category"] == "email")
    tc.patch(
        f"/api/v1/documents/{doc_id}/detections/{email_det['id']}",
        json={"status": "edited", "edited_replacement": "hariXX@gmail.com"},
    )
    outbound_queries.clear()
    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
         patch.object(httpx.Client, "get", fake_get):
        r2 = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
        assert r2.status_code == 200, r2.text
    for q in outbound_queries:
        assert "hariXX@gmail.com" not in q
        assert "secret.unscanned@example.com" not in q

    # 3. Oversized document exceeding external chunk budget fails cleanly with 413
    huge_text = " ".join(["This is an audit compliance sentence."] * 2000)
    huge_up = tc.post(
        "/api/v1/documents/upload",
        files={"file": ("huge.txt", huge_text.encode("utf-8"), "text/plain")},
    )
    huge_id = huge_up.json()["document"]["id"]
    tc.post(f"/api/v1/documents/{huge_id}/extract")
    with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
         patch.object(httpx.Client, "get", fake_get):
        r3 = tc.post(f"/api/v1/documents/{huge_id}/translate", json={"target_language": "ta"})
        assert r3.status_code == 413
        assert "size limit" in r3.json()["detail"].lower()


@pytest.mark.parametrize(
    "ext,mime",
    [
        ("pdf", "application/pdf"),
        ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("png", "image/png"),
        ("jpg", "image/jpeg"),
        ("jpeg", "image/jpeg"),
    ],
)
def test_rejected_detections_never_sent_to_mymemory_but_preserved_in_original_artifact(client, ext, mime):
    import io
    import docx
    from PIL import Image, ImageDraw
    from app.services.ocr.base import OcrLine, OcrResult

    tc, _ = client
    approved_email = "approved.secret@example.com"
    rejected_email = "rejected.keep@example.com"
    pending_phone = "9876543210"
    edited_pan = "ABCPD1234F"

    if ext == "pdf":
        content = _create_pdf([
            f"Approved: {approved_email}\nRejected: {rejected_email}\nPhone: {pending_phone}\nPAN: {edited_pan}"
        ])
    elif ext == "docx":
        d = docx.Document()
        d.add_paragraph(
            f"Approved: {approved_email} | Rejected: {rejected_email} | Phone: {pending_phone} | PAN: {edited_pan}"
        )
        buf = io.BytesIO()
        d.save(buf)
        content = buf.getvalue()
    else:
        img = Image.new("RGB", (900, 320), color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.text((30, 40), f"Approved: {approved_email}", fill=(20, 20, 20))
        draw.text((30, 100), f"Rejected: {rejected_email}", fill=(20, 20, 20))
        draw.text((30, 160), f"Phone: {pending_phone}", fill=(20, 20, 20))
        draw.text((30, 220), f"PAN: {edited_pan}", fill=(20, 20, 20))
        buf = io.BytesIO()
        img.save(buf, format="JPEG" if ext in {"jpg", "jpeg"} else "PNG")
        content = buf.getvalue()

    fake_ocr = OcrResult(
        text=(
            f"Approved: {approved_email}\n"
            f"Rejected: {rejected_email}\n"
            f"Phone: {pending_phone}\n"
            f"PAN: {edited_pan}"
        ),
        average_confidence=0.98,
        engine="mock-ocr",
        lines=[
            OcrLine(text=f"Approved: {approved_email}", confidence=0.98, bbox=[[30, 35], [520, 35], [520, 70], [30, 70]]),
            OcrLine(text=f"Rejected: {rejected_email}", confidence=0.98, bbox=[[30, 95], [520, 95], [520, 130], [30, 130]]),
            OcrLine(text=f"Phone: {pending_phone}", confidence=0.98, bbox=[[30, 155], [380, 155], [380, 190], [30, 190]]),
            OcrLine(text=f"PAN: {edited_pan}", confidence=0.98, bbox=[[30, 215], [320, 215], [320, 250], [30, 250]]),
        ],
        needs_review=False,
    )

    with patch("app.services.ocr.router.OcrRouter.run_ocr", return_value=fake_ocr):
        up = tc.post("/api/v1/documents/upload", files={"file": (f"sample.{ext}", content, mime)})
        assert up.status_code == 200, up.text
        doc_id = up.json()["document"]["id"]
        assert tc.post(f"/api/v1/documents/{doc_id}/extract").status_code == 200
        dets = tc.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]

        for d in dets:
            vp = d["value_preview"]
            if d["category"] == "email" and vp.startswith("appr"):
                tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"})
            elif d["category"] == "email" and vp.startswith("reje"):
                tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "rejected"})
            elif d["category"] == "pan":
                tc.patch(
                    f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                    json={"status": "edited", "edited_replacement": "ABCPXXXXXF"},
                )
            # Leave phone as pending

        outbound_queries: list[str] = []

        def fake_get(self, url, params=None, **kwargs):
            outbound_queries.append((params or {}).get("q", ""))
            return _mock_mymemory_response(
                200,
                {"responseStatus": 200, "responseData": {"translatedText": "பாதுகாப்பு ஆவணம்."}},
            )

        with patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
             patch.object(httpx.Client, "get", fake_get):
            tr = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
            assert tr.status_code == 200, tr.text
            tr_text = tr.json()["full_translated_text"]
            assert "[REDACTED_EMAIL]" in tr_text
            assert "[REDACTED_PHONE]" in tr_text
            assert "[REDACTED_PAN]" in tr_text

        # Neither approved, rejected, pending, nor edited sensitive values may reach MyMemory
        assert outbound_queries
        for q in outbound_queries:
            assert approved_email not in q
            assert rejected_email not in q
            assert pending_phone not in q
            assert edited_pan not in q
            assert "ABCPXXXXXF" not in q

        # Stored review decision for rejected detection must remain 'rejected'
        dets_after = tc.get(f"/api/v1/documents/{doc_id}/scan").json()["detections"]
        rej_dets = [d for d in dets_after if d["status"] == "rejected"]
        assert len(rej_dets) == 1

        # Original-language redaction must still preserve the rejected detection (PDF & DOCX check)
        if ext in {"pdf", "docx"}:
            # Approve the remaining pending phone before finalizing original-language redaction/verification
            for d in dets_after:
                if d["status"] == "pending":
                    tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"})
            red = tc.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
            assert red.status_code == 200, red.text
            ver = tc.post(f"/api/v1/documents/{doc_id}/verify").json()
            assert ver["status"] == "Verified", ver
            dl = tc.get(f"/api/v1/documents/{doc_id}/redacted/download")
            assert dl.status_code == 200
            if ext == "pdf":
                out_pdf = pymupdf.open(stream=dl.content, filetype="pdf")
                out_text = out_pdf.load_page(0).get_text("text")
                out_pdf.close()
                assert rejected_email in out_text
                assert approved_email not in out_text
                assert "ABCPXXXXXF" in out_text
            else:
                import zipfile
                with zipfile.ZipFile(io.BytesIO(dl.content)) as zf:
                    xml_str = zf.read("word/document.xml").decode("utf-8", errors="replace")
                assert rejected_email in xml_str
                assert approved_email not in xml_str
                assert "ABCPXXXXXF" in xml_str


def test_sarvam_mayura_en_to_ta_ta_to_en_privacy_and_mymemory_fallback(client):
    tc, _ = client
    pdf_bytes = _create_pdf(
        [
            "Approved: approved.secret@example.com\n"
            "Rejected: rejected.keep@example.com\n"
            "Phone: 9876543210\n"
            "PAN: ABCPD1234F\n"
            "The security audit report is ready."
        ]
    )
    up = tc.post("/api/v1/documents/upload", files={"file": ("sarvam_tr.pdf", pdf_bytes, "application/pdf")})
    doc_id = up.json()["document"]["id"]
    tc.post(f"/api/v1/documents/{doc_id}/extract")
    dets = tc.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]

    for d in dets:
        vp = d["value_preview"]
        if d["category"] == "email" and vp.startswith("appr"):
            tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "approved"})
        elif d["category"] == "email" and vp.startswith("reje"):
            tc.patch(f"/api/v1/documents/{doc_id}/detections/{d['id']}", json={"status": "rejected"})
        elif d["category"] == "pan":
            tc.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "edited", "edited_replacement": "ABCPXXXXXF"},
            )

    sarvam_calls: list[dict] = []

    def fake_sarvam_post(self, url, headers=None, json=None, **kwargs):
        sarvam_calls.append({"url": url, "headers": headers or {}, "json": json or {}})
        tgt = (json or {}).get("target_language_code")
        if tgt == "ta-IN":
            return _mock_mymemory_response(200, {"translated_text": "பாதுகாப்பு தணிக்கை அறிக்கை தயாராக உள்ளது."})
        return _mock_mymemory_response(200, {"translated_text": "The security audit report is ready."})

    # 1. Sarvam primary external provider for EN -> TA
    sarvam_settings = Settings(
        database_url=tc.app.dependency_overrides[get_settings]().database_url,
        storage_dir=tc.app.dependency_overrides[get_settings]().storage_dir,
        allow_model_download=False,
        enable_external_translation_fallback=True,
        sarvam_api_key="test-key-not-real",
    )
    orig_override = tc.app.dependency_overrides[get_settings]
    tc.app.dependency_overrides[get_settings] = lambda: sarvam_settings
    try:
        with patch("app.services.protection.translator.get_settings", return_value=sarvam_settings), \
             patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
             patch.object(httpx.Client, "post", fake_sarvam_post):
            tr = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
            assert tr.status_code == 200, tr.text
            data = tr.json()
            assert data["provider"] == "sarvam_mayura_en_ta"
            assert "[REDACTED_EMAIL]" in data["full_translated_text"]
            assert "[REDACTED_PHONE]" in data["full_translated_text"]
            assert "[REDACTED_PAN]" in data["full_translated_text"]
            assert re.search(r"[\u0B80-\u0BFF]", data["full_translated_text"])

        assert sarvam_calls
        for c in sarvam_calls:
            assert c["url"].endswith("/translate")
            assert c["headers"].get("api-subscription-key") == "test-key-not-real"
            assert c["json"].get("model") == "mayura:v1"
            assert c["json"].get("source_language_code") == "en-IN"
            assert c["json"].get("target_language_code") == "ta-IN"
            sent = c["json"].get("input", "")
            assert "approved.secret@example.com" not in sent
            assert "rejected.keep@example.com" not in sent
            assert "9876543210" not in sent
            assert "ABCPD1234F" not in sent
            assert "ABCPXXXXXF" not in sent
            assert "[REDACTED_" not in sent

        # 2. Sarvam TA -> EN
        with patch("app.services.protection.translator.get_settings", return_value=sarvam_settings), \
             patch.object(httpx.Client, "post", fake_sarvam_post):
            res_en = SarvamTranslationProvider().translate_pages(
                [MaskedPage(1, "தணிக்கை அறிக்கை [REDACTED_EMAIL] தயாராக உள்ளது.", 1)],
                target_language="en",
            )
            assert res_en.provider == "sarvam_mayura_en_ta"
            assert "[REDACTED_EMAIL]" in res_en.full_translated_text
            assert "The security audit report is ready." in res_en.full_translated_text

        # 3. Sarvam 429/401/402/403/5xx/timeout falls back to MyMemory when available
        for code in (401, 402, 403, 429, 503):
            with patch("app.services.protection.translator.get_settings", return_value=sarvam_settings), \
                 patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
                 patch.object(httpx.Client, "post", return_value=_mock_mymemory_response(code, {"error": "err"})), \
                 patch.object(
                     httpx.Client,
                     "get",
                     return_value=_mock_mymemory_response(
                         200,
                         {"responseStatus": 200, "responseData": {"translatedText": "பாதுகாப்பு அறிக்கை."}},
                     ),
                 ):
                fb = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
                assert fb.status_code == 200, fb.text
                assert fb.json()["provider"] == "mymemory_free_en_ta"

        # 4. When MyMemory is disabled, Sarvam error statuses propagate cleanly
        with patch("app.services.protection.translator.get_settings", return_value=sarvam_settings), \
             patch.object(LocalProtectedTranslationProvider, "is_configured", return_value=False), \
             patch.object(MyMemoryTranslationProvider, "is_configured", return_value=False):
            for code in (401, 402, 403, 429, 503):
                with patch.object(httpx.Client, "post", return_value=_mock_mymemory_response(code, {})):
                    err_resp = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
                    assert err_resp.status_code == code
            with patch.object(httpx.Client, "post", side_effect=httpx.ReadTimeout("timeout")):
                to_resp = tc.post(f"/api/v1/documents/{doc_id}/translate", json={"target_language": "ta"})
                assert to_resp.status_code == 504
    finally:
        tc.app.dependency_overrides[get_settings] = orig_override
