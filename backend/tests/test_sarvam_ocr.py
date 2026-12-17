import io
import json
import logging
from pathlib import Path
import re
import httpx
from PIL import Image, ImageDraw, ImageFont
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app
from app.services.extraction.extractors import extract_document
from app.services.ocr.sarvam_provider import (
    SarvamDocumentAiProvider,
    map_sarvam_coordinates,
)


FAKE_TEST_KEY = "sk_sarvam_synthetic_test_secret_987654321"


def _make_png_bytes(width: int = 800, height: int = 400, label: str = "SYNTHETIC") -> bytes:
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((40, 40), label, fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_scanned_pdf_bytes(num_pages: int = 1, rotate: int = 0) -> bytes:
    doc = pymupdf.open()
    for idx in range(num_pages):
        page = doc.new_page(width=595, height=842)
        if rotate:
            page.set_rotation(rotate)
        img_bytes = _make_png_bytes(600, 300, f"Scanned Page {idx + 1}")
        page.insert_image(page.rect, stream=img_bytes)
    raw = doc.tobytes()
    doc.close()
    return raw


def _build_mock_transport(
    pages_payload,
    *,
    submit_status: int = 200,
    poll_statuses: list[str] | None = None,
    poll_http_status: int = 200,
    results_http_status: int = 200,
    raise_timeout: bool = False,
    captured_requests: list[httpx.Request] | None = None,
    wrap_documents: bool = True,
    post_redaction_pages_payload=None,
) -> httpx.MockTransport:
    poll_seq = list(poll_statuses or ["completed"])
    poll_idx = 0
    is_redacted_upload = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_idx, is_redacted_upload
        if captured_requests is not None:
            captured_requests.append(request)

        if raise_timeout:
            raise httpx.ReadTimeout("Simulated Sarvam timeout", request=request)

        path = request.url.path
        if path == "/doc-ai/v1/job/parse" and request.method == "POST":
            if submit_status != 200:
                return httpx.Response(submit_status, json={"detail": "error"})
            body_preview = request.read().decode("latin1", errors="ignore")
            is_redacted_upload = 'filename="redacted_' in body_preview
            return httpx.Response(
                201,
                json={"job_id": "job_mock_001", "status": "pending"},
            )

        if path == "/doc-ai/v1/job/job_mock_001/status" and request.method == "GET":
            if poll_http_status != 200:
                return httpx.Response(poll_http_status, json={"detail": "poll error"})
            state = poll_seq[min(poll_idx, len(poll_seq) - 1)]
            poll_idx += 1
            return httpx.Response(200, json={"job_id": "job_mock_001", "status": state})

        if path == "/doc-ai/v1/job/job_mock_001/results" and request.method == "GET":
            if results_http_status != 200:
                return httpx.Response(results_http_status, json={"detail": "results error"})
            active_payload = (
                post_redaction_pages_payload
                if (is_redacted_upload and post_redaction_pages_payload is not None)
                else pages_payload
            )
            if wrap_documents:
                return httpx.Response(
                    200,
                    json={
                        "job_id": "job_mock_001",
                        "type": "digitise",
                        "status": "completed",
                        "documents": [
                            {
                                "filename": "doc",
                                "status": "completed",
                                "partial": False,
                                "warnings": [],
                                "pages": active_payload,
                            }
                        ],
                    },
                )
            return httpx.Response(200, json={"pages": active_payload})

        return httpx.Response(404, json={"detail": "unknown mock route"})

    return httpx.MockTransport(handler)


def _settings_with_key(key: str = FAKE_TEST_KEY, tmp_path: Path | None = None) -> Settings:
    kwargs = {
        "sarvam_api_key": key,
        "sarvam_poll_interval_seconds": 0.0,
        "sarvam_max_polls": 5,
    }
    if tmp_path is not None:
        kwargs["database_url"] = f"sqlite:///{tmp_path / 'zguard.db'}"
        kwargs["storage_dir"] = str(tmp_path / "storage")
    return Settings(**kwargs)


@pytest.fixture()
def api_client(tmp_path: Path):
    test_settings = _settings_with_key(FAKE_TEST_KEY, tmp_path)
    engine = create_engine(
        test_settings.database_url,
        connect_args={"check_same_thread": False},
        future=True,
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

    with TestClient(app) as client:
        yield client, test_settings, tmp_path

    engine.dispose()


# ---------------------------------------------------------------------------
# 1-6. Printed, Handwritten, Mixed (English, Tamil, Mixed En-Ta)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "case_name,content_type,lang,expected_text",
    [
        ("english_printed", "printed", "en-IN", "Invoice Total INR 4200"),
        ("english_handwritten", "handwritten", "en-IN", "Handwritten note for Arjun"),
        ("tamil_printed", "printed", "ta-IN", "தமிழ் அச்சிடப்பட்ட ஆவணம் எண் 102"),
        ("tamil_handwritten", "handwritten", "ta-IN", "கையெழுத்து தமிழ் குறிப்பு கதிர்"),
        ("mixed_en_ta_handwritten", "handwritten", "indic", "Name: Ravi / பெயர்: ரவி"),
        ("mixed_printed_handwritten", "mixed", "indic", "Printed Header / கையெழுத்து குறிப்பு"),
    ],
)
def test_sarvam_languages_and_content_types(
    tmp_path: Path, case_name: str, content_type: str, lang: str, expected_text: str
):
    img_path = tmp_path / f"{case_name}.png"
    img_path.write_bytes(_make_png_bytes(800, 400, case_name))

    captured: list[httpx.Request] = []
    transport = _build_mock_transport(
        [
            {
                "page_num": 1,
                "image_width": 800,
                "image_height": 400,
                "language": lang,
                "blocks": [
                    {
                        "block_id": "b1",
                        "coordinates": {"x1": 40, "y1": 50, "x2": 500, "y2": 110},
                        "layout_tag": "paragraph",
                        "confidence": 0.94,
                        "reading_order": 1,
                        "text": expected_text,
                    }
                ],
            }
        ],
        poll_statuses=["running", "completed"],
        captured_requests=captured,
    )
    provider = SarvamDocumentAiProvider(
        settings=_settings_with_key(),
        transport=transport,
        sleep_fn=lambda _: None,
    )

    result = extract_document(
        path=img_path,
        extension="png",
        document_id=f"doc-{case_name}",
        use_cloud_ocr=True,
        cloud_consent=True,
        content_type=content_type,
        language=lang,
        sarvam_provider=provider,
    )

    assert result.provider_used == "sarvam_document_ai"
    assert result.fallback_used is False
    assert result.cloud_consent_given is True
    assert expected_text in result.full_text
    assert result.pages[0].engine == "sarvam_document_ai"
    assert result.pages[0].confidence == pytest.approx(0.94)
    assert len(result.pages[0].ocr_lines) == 1
    assert result.pages[0].ocr_lines[0]["bbox"] == [
        [40.0, 50.0],
        [500.0, 50.0],
        [500.0, 110.0],
        [40.0, 110.0],
    ]

    # Verify auth header and multipart content_type parameter sent to Sarvam
    submit_req = captured[0]
    assert submit_req.headers["api-subscription-key"] == FAKE_TEST_KEY
    body_bytes = submit_req.read()
    assert f'name="content_type"\r\n\r\n{content_type}'.encode() in body_bytes


# ---------------------------------------------------------------------------
# 7-9. Scanned PDF, Bounding-box Coordinate Scaling, & Rotated Page Handling
# ---------------------------------------------------------------------------
def test_sarvam_scanned_pdf_and_rotated_coordinate_scaling(tmp_path: Path):
    # Rotated 90 deg: upright page rect becomes width=842pt, height=595pt -> at 200 DPI: ~2338.89 x 1652.78 px
    pdf_path = tmp_path / "rotated_scan.pdf"
    pdf_path.write_bytes(_make_scanned_pdf_bytes(num_pages=2, rotate=90))

    transport = _build_mock_transport(
        [
            {
                "page_num": 1,
                "image_width": 1000,
                "image_height": 1000,
                "blocks": [
                    {
                        "block_id": "p1b1",
                        "coordinates": {"x1": 100, "y1": 200, "x2": 500, "y2": 300},
                        "confidence": 0.92,
                        "reading_order": 1,
                        "text": "Page One Scanned Text",
                    }
                ],
            },
            {
                "page_num": 2,
                "image_width": 1000,
                "image_height": 500,
                "blocks": [
                    {
                        "block_id": "p2b1",
                        "coordinates": [250, 100, 750, 200],
                        "confidence": 0.89,
                        "reading_order": 1,
                        "text": "Page Two Scanned Text",
                    }
                ],
            },
        ]
    )
    provider = SarvamDocumentAiProvider(
        settings=_settings_with_key(),
        transport=transport,
        sleep_fn=lambda _: None,
    )

    result = extract_document(
        path=pdf_path,
        extension="pdf",
        document_id="doc-rot-pdf",
        use_cloud_ocr=True,
        cloud_consent=True,
        sarvam_provider=provider,
    )

    assert result.total_pages == 2
    assert result.method == "ocr"
    assert result.provider_used == "sarvam_document_ai"

    expected_w = round(842.0 * 200.0 / 72.0, 2)
    expected_h = round(595.0 * 200.0 / 72.0, 2)

    p1_bbox = result.pages[0].ocr_lines[0]["bbox"]
    assert p1_bbox[0][0] == pytest.approx(round(0.1 * expected_w, 2), abs=0.05)
    assert p1_bbox[1][0] == pytest.approx(round(0.5 * expected_w, 2), abs=0.05)
    assert p1_bbox[0][1] == pytest.approx(round(0.2 * expected_h, 2), abs=0.05)
    assert p1_bbox[2][1] == pytest.approx(round(0.3 * expected_h, 2), abs=0.05)

    # Normalized [0..1] bbox mapping unit test
    norm_bbox = map_sarvam_coordinates(
        {"x1": 0.1, "y1": 0.2, "x2": 0.6, "y2": 0.4},
        src_width=None,
        src_height=None,
        target_width=1000.0,
        target_height=500.0,
    )
    assert norm_bbox == [[100.0, 100.0], [600.0, 100.0], [600.0, 200.0], [100.0, 200.0]]


# ---------------------------------------------------------------------------
# 10-11. Missing/Malformed BBoxes & Low-Confidence Human Review Routing
# ---------------------------------------------------------------------------
def test_sarvam_missing_bbox_and_low_confidence_routes_to_review(tmp_path: Path):
    img_path = tmp_path / "uncertain.png"
    img_path.write_bytes(_make_png_bytes(800, 400, "Uncertain"))

    transport = _build_mock_transport(
        [
            {
                "page_num": 1,
                "image_width": 800,
                "image_height": 400,
                "blocks": [
                    {
                        "block_id": "missing_coords",
                        "coordinates": {"x1": 300, "y1": 100, "x2": 100, "y2": 150},  # invalid x2 < x1
                        "confidence": 0.91,
                        "reading_order": 1,
                        "text": "Malformed box line",
                    },
                    {
                        "block_id": "low_conf",
                        "coordinates": {"x1": 20, "y1": 200, "x2": 300, "y2": 240},
                        "confidence": 0.45,
                        "reading_order": 2,
                        "text": "Blurry handwriting line",
                    },
                ],
            }
        ]
    )
    provider = SarvamDocumentAiProvider(
        settings=_settings_with_key(),
        transport=transport,
        sleep_fn=lambda _: None,
    )

    result = extract_document(
        path=img_path,
        extension="png",
        document_id="doc-review",
        use_cloud_ocr=True,
        cloud_consent=True,
        sarvam_provider=provider,
    )

    assert result.needs_review is True
    assert result.pages[0].needs_review is True
    assert result.pages[0].ocr_lines[0]["bbox"] is None
    assert result.pages[0].ocr_lines[1]["confidence"] == pytest.approx(0.45)
    warnings_joined = " ".join(result.pages[0].warnings).lower()
    assert "malformed bounding boxes" in warnings_joined
    assert "below 70% confidence" in warnings_joined


# ---------------------------------------------------------------------------
# 12-15. Auth Failure, Timeout, Rate Limit, Missing Key -> Local OCR Fallback
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "failure_case,key,transport_kwargs",
    [
        ("auth_401", FAKE_TEST_KEY, {"submit_status": 401}),
        ("rate_limit_429", FAKE_TEST_KEY, {"submit_status": 429}),
        ("timeout", FAKE_TEST_KEY, {"raise_timeout": True}),
        ("missing_api_key", "", {"submit_status": 200}),
    ],
)
def test_sarvam_failures_trigger_explicit_local_fallback(
    tmp_path: Path, failure_case: str, key: str, transport_kwargs: dict
):
    img_path = tmp_path / f"{failure_case}.png"
    img_path.write_bytes(_make_png_bytes(500, 200, "ZGUARD TEST"))

    transport = _build_mock_transport([], **transport_kwargs)
    provider = SarvamDocumentAiProvider(
        settings=_settings_with_key(key=key),
        transport=transport,
        sleep_fn=lambda _: None,
    )

    result = extract_document(
        path=img_path,
        extension="png",
        document_id=f"doc-{failure_case}",
        use_cloud_ocr=True,
        cloud_consent=True,
        sarvam_provider=provider,
    )

    assert result.fallback_used is True
    assert result.fallback_reason is not None
    assert result.provider_used != "sarvam_document_ai"
    assert any("fallback" in w.lower() for w in result.warnings)


# ---------------------------------------------------------------------------
# 16-17. Cloud Consent Enforcement via HTTP & Extractor
# ---------------------------------------------------------------------------
def test_cloud_consent_rejection_prevents_transmission(api_client, tmp_path: Path, monkeypatch):
    client, _, _ = api_client
    img_bytes = _make_png_bytes(400, 200, "Consent Test")
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("consent.png", img_bytes, "image/png")},
    )
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]

    called = False

    def spy_parse(*args, **kwargs):
        nonlocal called
        called = True
        raise AssertionError("Sarvam API must NEVER be called without explicit consent!")

    monkeypatch.setattr(SarvamDocumentAiProvider, "parse_document", spy_parse)

    # Reject when use_cloud_ocr=True and cloud_consent=False
    resp = client.post(
        f"/api/v1/documents/{doc_id}/extract",
        json={"use_cloud_ocr": True, "cloud_consent": False, "content_type": "mixed"},
    )
    assert resp.status_code == 400
    assert "consent" in resp.json()["detail"].lower()
    assert called is False

    # Direct extractor call also refuses without consent
    img_path = tmp_path / "consent_direct.png"
    img_path.write_bytes(img_bytes)
    with pytest.raises(ValueError, match="consent"):
        extract_document(
            path=img_path,
            extension="png",
            document_id="doc-consent",
            use_cloud_ocr=True,
            cloud_consent=False,
        )


def test_cloud_consent_acceptance_permits_sarvam_and_hides_secret(
    api_client, monkeypatch, caplog
):
    client, test_settings, _ = api_client
    img_bytes = _make_png_bytes(700, 300, "PAN: ABCPK1234F")
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("approved_consent.png", img_bytes, "image/png")},
    )
    doc_id = up.json()["document"]["id"]

    def fake_build_client(self, settings):
        transport = _build_mock_transport(
            [
                {
                    "page_num": 1,
                    "image_width": 700,
                    "image_height": 300,
                    "blocks": [
                        {
                            "block_id": "b1",
                            "coordinates": {"x1": 30, "y1": 30, "x2": 320, "y2": 80},
                            "confidence": 0.96,
                            "reading_order": 1,
                            "text": "PAN: ABCPK1234F",
                        }
                    ],
                }
            ]
        )
        return httpx.Client(base_url=settings.sarvam_base_url, transport=transport)

    monkeypatch.setattr(SarvamDocumentAiProvider, "_build_client", fake_build_client)
    caplog.set_level(logging.DEBUG)

    ext_resp = client.post(
        f"/api/v1/documents/{doc_id}/extract",
        json={"use_cloud_ocr": True, "cloud_consent": True, "content_type": "printed"},
    )
    assert ext_resp.status_code == 200
    body = ext_resp.json()
    assert body["provider_used"] == "sarvam_document_ai"
    assert body["fallback_used"] is False
    assert "ABCPK1234F" in body["full_text"]

    # 18. Ensure API key NEVER leaks in health, extract, audit, logs, repr, or frontend files
    health_resp = client.get("/api/v1/health")
    assert health_resp.status_code == 200
    assert health_resp.json()["sarvam_configured"] is True
    assert "45 days" in health_resp.json()["sarvam_retention_notice"]

    audit_resp = client.get("/api/v1/audit")
    assert audit_resp.status_code == 200

    combined_outputs = (
        json.dumps(ext_resp.json())
        + json.dumps(health_resp.json())
        + json.dumps(audit_resp.json())
        + repr(test_settings)
        + caplog.text
    )
    assert FAKE_TEST_KEY not in combined_outputs

    frontend_src = Path(__file__).resolve().parents[2] / "frontend" / "src"
    for ts_file in list(frontend_src.rglob("*.ts")) + list(frontend_src.rglob("*.tsx")):
        if ts_file.name.endswith(".test.tsx"):
            continue
        content = ts_file.read_text(encoding="utf-8", errors="ignore")
        assert "SARVAM_API_KEY" not in content
        assert "api-subscription-key" not in content
        assert not re.search(r"sk_sarvam_", content)


# ---------------------------------------------------------------------------
# 19. End-to-End Compatibility: Sarvam OCR -> Scanner -> Redaction -> Verification
# ---------------------------------------------------------------------------
def test_sarvam_ocr_flows_through_scan_redaction_and_verification(api_client, monkeypatch):
    client, _, _ = api_client
    img_bytes = _make_png_bytes(800, 300, "PAN: ABCPK1234F")
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("e2e_sarvam.png", img_bytes, "image/png")},
    )
    doc_id = up.json()["document"]["id"]

    # Return coordinates covering the drawn text area (40,40 -> 260,80) on 800x300
    def fake_build_client(self, settings):
        transport = _build_mock_transport(
            [
                {
                    "page_num": 1,
                    "image_width": 800,
                    "image_height": 300,
                    "blocks": [
                        {
                            "block_id": "b1",
                            "coordinates": {"x1": 35, "y1": 35, "x2": 280, "y2": 85},
                            "confidence": 0.97,
                            "reading_order": 1,
                            "text": "PAN: ABCPK1234F",
                        }
                    ],
                }
            ],
            post_redaction_pages_payload=[
                {"page_num": 1, "image_width": 800, "image_height": 300, "blocks": []}
            ],
        )
        return httpx.Client(base_url=settings.sarvam_base_url, transport=transport)

    monkeypatch.setattr(SarvamDocumentAiProvider, "_build_client", fake_build_client)

    ext = client.post(
        f"/api/v1/documents/{doc_id}/extract",
        json={"use_cloud_ocr": True, "cloud_consent": True, "content_type": "printed"},
    )
    assert ext.status_code == 200

    scan = client.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert scan.status_code == 200
    detections = scan.json()["detections"]
    pan_det = next(d for d in detections if d["category"] == "pan")

    rev = client.patch(
        f"/api/v1/documents/{doc_id}/detections/{pan_det['id']}",
        json={"status": "approved"},
    )
    assert rev.status_code == 200

    redact = client.post(
        f"/api/v1/documents/{doc_id}/redact",
        json={"strip_metadata": True, "variant": "original"},
    )
    assert redact.status_code == 200
    assert redact.json()["redacted_regions_count"] >= 1

    verify = client.post(
        f"/api/v1/documents/{doc_id}/verify",
        json={"variant": "original"},
    )
    assert verify.status_code == 200
    vbody = verify.json()
    assert vbody["status"] == "Verified"
    assert vbody["download_allowed"] is True


# ---------------------------------------------------------------------------
# 20. Reading Order, Missing Confidence (bbox_norm), & EXIF-Rotated JPEG
# ---------------------------------------------------------------------------
def test_sarvam_reading_order_bbox_norm_and_no_fake_confidence(tmp_path: Path):
    img = Image.new("RGB", (600, 300), "white")
    exif = img.getexif()
    exif[274] = 6  # 90 deg CW EXIF orientation
    img_path = tmp_path / "exif_rot.jpg"
    img.save(img_path, format="JPEG", exif=exif)

    transport = _build_mock_transport(
        [
            {
                "page_num": 1,
                "image_width": 300,
                "image_height": 600,
                "blocks": [
                    {
                        "block_id": "b2",
                        "bbox_norm": [0.1, 0.5, 0.9, 0.7],
                        "reading_order": 2,
                        "text": "Second Block Phone: +91 9876543210",
                    },
                    {
                        "block_id": "b1",
                        "coordinates": {"x1": 30, "y1": 30, "x2": 270, "y2": 90},
                        "reading_order": 1,
                        "text": "First Block Header",
                    },
                ],
            }
        ],
        wrap_documents=True,
    )
    provider = SarvamDocumentAiProvider(
        settings=_settings_with_key(),
        transport=transport,
        sleep_fn=lambda _: None,
    )

    result = extract_document(
        path=img_path,
        extension="jpeg",
        document_id="doc-order",
        use_cloud_ocr=True,
        cloud_consent=True,
        content_type="printed",
        sarvam_provider=provider,
    )

    lines = result.pages[0].text.splitlines()
    assert lines[0] == "First Block Header"
    assert lines[1] == "Second Block Phone: +91 9876543210"
    assert result.pages[0].confidence is None  # Never fabricates confidence when Sarvam omits it
    assert result.pages[0].ocr_lines[1]["bbox"] is not None
    assert "exif_upright_only" in result.pages[0].preprocessing_steps


# ---------------------------------------------------------------------------
# 21. Extraction Reuse & Duplicate Cloud Request Prevention
# ---------------------------------------------------------------------------
def test_extraction_reuses_unchanged_result_and_prevents_duplicate_sarvam_calls(
    api_client, monkeypatch
):
    client, _, _ = api_client
    img_bytes = _make_png_bytes(600, 200, "PAN: ABCPK1234F")
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("cache_test.png", img_bytes, "image/png")},
    )
    doc_id = up.json()["document"]["id"]

    parse_calls = 0

    def counting_build_client(self, settings):
        nonlocal parse_calls
        parse_calls += 1
        transport = _build_mock_transport(
            [
                {
                    "page_num": 1,
                    "image_width": 600,
                    "image_height": 200,
                    "blocks": [
                        {
                            "block_id": "b1",
                            "coordinates": {"x1": 20, "y1": 20, "x2": 300, "y2": 80},
                            "reading_order": 1,
                            "text": "PAN: ABCPK1234F",
                        }
                    ],
                }
            ]
        )
        return httpx.Client(base_url=settings.sarvam_base_url, transport=transport)

    monkeypatch.setattr(SarvamDocumentAiProvider, "_build_client", counting_build_client)

    req_body = {"use_cloud_ocr": True, "cloud_consent": True, "content_type": "mixed", "language": "en-IN"}
    r1 = client.post(f"/api/v1/documents/{doc_id}/extract", json=req_body)
    assert r1.status_code == 200
    assert r1.json()["reused_cached"] is False
    assert parse_calls == 1

    # Second call with identical config reuses cached extraction without calling Sarvam again
    r2 = client.post(f"/api/v1/documents/{doc_id}/extract", json=req_body)
    assert r2.status_code == 200
    assert r2.json()["reused_cached"] is True
    assert parse_calls == 1

    # Explicit force=True bypasses cache
    r3 = client.post(f"/api/v1/documents/{doc_id}/extract", json={**req_body, "force": True})
    assert r3.status_code == 200
    assert r3.json()["reused_cached"] is False
    assert parse_calls == 2


# ---------------------------------------------------------------------------
# 22. Privacy Scanner <70% Confidence + OCR Correction + Safety Verification Gate
# ---------------------------------------------------------------------------
def test_low_confidence_scanner_works_and_blocks_verification_until_reviewed(
    api_client, monkeypatch
):
    client, _, _ = api_client
    img_bytes = _make_png_bytes(800, 300, "PAN: ABCPK1234F")
    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("low_conf.png", img_bytes, "image/png")},
    )
    doc_id = up.json()["document"]["id"]

    # Simulate low confidence (0.52 < 0.70) with corrupted email needing correction
    def fake_build_client(self, settings):
        transport = _build_mock_transport(
            [
                {
                    "page_num": 1,
                    "image_width": 800,
                    "image_height": 300,
                    "blocks": [
                        {
                            "block_id": "b1",
                            "coordinates": {"x1": 30, "y1": 30, "x2": 320, "y2": 90},
                            "confidence": 0.52,
                            "reading_order": 1,
                            "text": "PAN: ABCPK1234F\nhari123 @ gmail.wm",
                        }
                    ],
                }
            ],
            post_redaction_pages_payload=[
                {"page_num": 1, "image_width": 800, "image_height": 300, "blocks": []}
            ],
        )
        return httpx.Client(base_url=settings.sarvam_base_url, transport=transport)

    monkeypatch.setattr(SarvamDocumentAiProvider, "_build_client", fake_build_client)

    ext = client.post(
        f"/api/v1/documents/{doc_id}/extract",
        json={"use_cloud_ocr": True, "cloud_consent": True, "content_type": "handwritten"},
    )
    assert ext.status_code == 200
    assert ext.json()["needs_review"] is True
    assert ext.json()["pages"][0]["confidence"] == pytest.approx(0.52)

    # 1. Privacy Scanner MUST STILL RUN cleanly even when OCR confidence < 70%!
    scan = client.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert scan.status_code == 200
    dets = scan.json()["detections"]
    assert any(d["category"] == "pan" for d in dets)
    pan_det = next(d for d in dets if d["category"] == "pan")
    client.patch(
        f"/api/v1/documents/{doc_id}/detections/{pan_det['id']}",
        json={"status": "approved"},
    )

    # 2. Redacting + Verifying BEFORE resolving <70% OCR uncertainty MUST FAIL & block download!
    red = client.post(
        f"/api/v1/documents/{doc_id}/redact",
        json={"strip_metadata": True, "variant": "original"},
    )
    assert red.status_code == 200
    ver_blocked = client.post(f"/api/v1/documents/{doc_id}/verify", json={"variant": "original"})
    assert ver_blocked.status_code == 200
    vb = ver_blocked.json()
    assert vb["status"] == "Failed"
    assert vb["download_allowed"] is False
    assert any(c["id"] == "chk-ocr-safety" and c["status"] == "failed" for c in vb["checks"])

    dl_blocked = client.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=original")
    assert dl_blocked.status_code == 403

    # 3. User corrects uncertain OCR text -> original_text stays preserved -> re-scan detects email -> verify succeeds
    corr = client.patch(
        f"/api/v1/documents/{doc_id}/extraction/pages/1",
        json={"text": "PAN: ABCPK1234F", "confirm_reviewed": True},
    )
    assert corr.status_code == 200
    cbody = corr.json()
    assert cbody["needs_review"] is False
    assert cbody["pages"][0]["ocr_reviewed"] is True
    assert "gmail.wm" in (cbody["pages"][0]["original_text"] or "")

    scan2 = client.post(f"/api/v1/documents/{doc_id}/scan", json={})
    assert scan2.status_code == 200
    for d in scan2.json()["detections"]:
        client.patch(
            f"/api/v1/documents/{doc_id}/detections/{d['id']}",
            json={"status": "approved"},
        )
    client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True, "variant": "original"})
    ver_ok = client.post(f"/api/v1/documents/{doc_id}/verify", json={"variant": "original"})
    assert ver_ok.status_code == 200
    vok = ver_ok.json()
    assert vok["status"] == "Verified"
    assert vok["download_allowed"] is True


# ---------------------------------------------------------------------------
# 23. Multi-Line Sarvam Block Redaction Preserves Adjacent Rejected Line
# ---------------------------------------------------------------------------
def test_multiline_sarvam_block_redaction_only_targets_approved_row(api_client, monkeypatch):
    client, _, _ = api_client
    font = ImageFont.load_default(size=28)
    img = Image.new("RGB", (800, 300), "white")
    draw = ImageDraw.Draw(img)
    line1 = "PAN: ABCPK1234F"
    line2 = "Email: keep@example.com"
    draw.text((40, 40), line1, fill=(0, 0, 0), font=font)
    draw.text((40, 120), line2, fill=(0, 0, 0), font=font)
    bb1 = draw.textbbox((40, 40), line1, font=font)
    bb2 = draw.textbbox((40, 120), line2, font=font)
    block_x1 = min(bb1[0], bb2[0]) - 4
    block_y1 = bb1[1] - 4
    block_x2 = max(bb1[2], bb2[2]) + 4
    block_y2 = bb2[3] + 4

    buf = io.BytesIO()
    img.save(buf, format="PNG")

    up = client.post(
        "/api/v1/documents/upload",
        files={"file": ("multiline_block.png", buf.getvalue(), "image/png")},
    )
    doc_id = up.json()["document"]["id"]

    def fake_build_client(self, settings):
        transport = _build_mock_transport(
            [
                {
                    "page_num": 1,
                    "image_width": 800,
                    "image_height": 300,
                    "blocks": [
                        {
                            "block_id": "b1",
                            "coordinates": {
                                "x1": block_x1,
                                "y1": block_y1,
                                "x2": block_x2,
                                "y2": block_y2,
                            },
                            "reading_order": 1,
                            "text": f"{line1}\n{line2}",
                        }
                    ],
                }
            ],
            post_redaction_pages_payload=[
                {
                    "page_num": 1,
                    "image_width": 800,
                    "image_height": 300,
                    "blocks": [
                        {
                            "block_id": "b2",
                            "coordinates": {
                                "x1": bb2[0],
                                "y1": bb2[1],
                                "x2": bb2[2],
                                "y2": bb2[3],
                            },
                            "reading_order": 1,
                            "text": line2,
                        }
                    ],
                }
            ],
        )
        return httpx.Client(base_url=settings.sarvam_base_url, transport=transport)

    monkeypatch.setattr(SarvamDocumentAiProvider, "_build_client", fake_build_client)
    client.post(
        f"/api/v1/documents/{doc_id}/extract",
        json={"use_cloud_ocr": True, "cloud_consent": True, "content_type": "printed"},
    )
    scan = client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()
    pan_det = next(d for d in scan["detections"] if d["category"] == "pan")
    email_det = next(d for d in scan["detections"] if d["category"] == "email")

    client.patch(f"/api/v1/documents/{doc_id}/detections/{pan_det['id']}", json={"status": "approved"})
    client.patch(f"/api/v1/documents/{doc_id}/detections/{email_det['id']}", json={"status": "rejected"})

    client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True, "variant": "original"})
    ver = client.post(f"/api/v1/documents/{doc_id}/verify", json={"variant": "original"}).json()
    assert ver["status"] == "Verified"

    dl = client.get(f"/api/v1/documents/{doc_id}/redacted/download?variant=original")
    assert dl.status_code == 200
    red_img = Image.open(io.BytesIO(dl.content))
    # Bottom row where rejected email sits must NOT be solid black
    assert red_img.getpixel((60, 125)) != (0, 0, 0) or red_img.getpixel((100, 125)) != (0, 0, 0)
