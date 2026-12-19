import io
from pathlib import Path
import docx
import pymupdf
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, get_db
from app.main import create_app


@pytest.fixture()
def client(tmp_path: Path):
    db_path = tmp_path / "test_addr_reg.db"
    storage_path = tmp_path / "storage"
    test_settings = Settings(database_url=f"sqlite:///{db_path}", storage_dir=str(storage_path))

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


def test_pdf_approved_edited_and_rejected_addresses_same_page(client):
    test_client, _ = client

    pdf = pymupdf.open()
    page = pdf.new_page()
    # Three distinct address lines + email on the same page with normal spacing
    page.insert_text((50, 72), "Address: 101 Secret Lane, Mumbai 400001")
    page.insert_text((50, 110), "Address: 202 Office Park, Chennai 600001")
    page.insert_text((50, 148), "Address: 303 Edit Street, Pune 411001")
    page.insert_text((50, 186), "Email: user.alert@example.com")
    pdf_bytes = pdf.tobytes()
    pdf.close()

    up = test_client.post(
        "/api/v1/documents/upload",
        files={"file": ("addresses.pdf", pdf_bytes, "application/pdf")},
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]

    addr_dets = [d for d in dets if d["category"] == "address"]
    email_dets = [d for d in dets if d["category"] == "email"]
    assert len(addr_dets) == 3
    assert len(email_dets) == 1

    # Approve 101 Secret Lane, Reject 202 Office Park, Edit 303 Edit Street -> '303 Edit Street, Pune 411001'
    for d in addr_dets:
        vp = d["value_preview"]
        if vp.startswith("101"):
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "approved"},
            )
        elif vp.startswith("202"):
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "rejected"},
            )
        else:
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{d['id']}",
                json={"status": "edited", "edited_replacement": "303 Edit Street, Pune 411001"},
            )

    test_client.patch(
        f"/api/v1/documents/{doc_id}/detections/{email_dets[0]['id']}",
        json={"status": "approved"},
    )

    red = test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200

    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver
    assert ver["download_allowed"] is True

    dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
    out_pdf = pymupdf.open(stream=dl.content, filetype="pdf")
    out_text = out_pdf.load_page(0).get_text("text")
    out_pdf.close()

    assert "101 Secret Lane" not in out_text
    assert "303 Edit Street" not in out_text
    assert "user.alert@example.com" not in out_text
    assert "202 Office Park, Chennai 600001" in out_text


def test_docx_table_rejected_address_preserved_and_verified(client):
    test_client, _ = client

    d = docx.Document()
    d.add_paragraph("Email: secret.docx@example.com")
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Office Location"
    table.cell(0, 1).text = "42 MG Road, Sector 5, Chennai 600001"

    buf = io.BytesIO()
    d.save(buf)

    up = test_client.post(
        "/api/v1/documents/upload",
        files={
            "file": (
                "office.docx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    doc_id = up.json()["document"]["id"]
    test_client.post(f"/api/v1/documents/{doc_id}/extract")
    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]

    for det in dets:
        if det["category"] == "address":
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{det['id']}",
                json={"status": "rejected"},
            )
        else:
            test_client.patch(
                f"/api/v1/documents/{doc_id}/detections/{det['id']}",
                json={"status": "approved"},
            )

    red = test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200

    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver
    assert ver["download_allowed"] is True


def test_docx_pin_heuristic_address_split_across_runs_cells_and_paragraphs(client):
    """
    Regression: approving Physical Address (PIN Heuristic) in DOCX must locate and redact
    addresses split across formatted runs, <w:br/> soft breaks, <w:tab/>, Unicode variants,
    table cells, and multi-paragraph cells including the PIN while preserving formatting.
    """
    test_client, _ = client

    d = docx.Document()
    # 1. Paragraph split across multiple formatted runs + zero-width space + non-breaking space before PIN
    p_runs = d.add_paragraph()
    r0 = p_runs.add_run("Office Record — Permanent Address: ")
    r0.bold = True
    r1 = p_runs.add_run("No. 78 Nehru\u200b Street, ")
    r1.bold = True
    r2 = p_runs.add_run("Adyar,  Chennai\u00a0")
    r2.italic = True
    p_runs.add_run("600020.")

    # 2. Additional sensitive detection in body paragraph (multiple redactions in same DOCX)
    d.add_paragraph("Contact Email: docx.verify@example.com")

    # 3. Table rows:
    #    - Row 0: standard cell
    #    - Row 1: multi-paragraph cell
    #    - Row 2: single cell with soft break (<w:br/>) + tab (<w:tab/>) + PIN punctuation
    tbl = d.add_table(rows=3, cols=2)
    tbl.cell(0, 0).text = "Branch Office"
    tbl.cell(0, 1).text = "19 Mount Road, Guindy, Chennai 600032"
    tbl.cell(1, 0).text = "Dispatch Hub"
    c1 = tbl.cell(1, 1)
    c1.paragraphs[0].text = "Plot 12B Velachery Main Road"
    c1.add_paragraph("Chennai 600042")
    tbl.cell(2, 0).text = "Regional Depot"
    c2_p = tbl.cell(2, 1).paragraphs[0]
    br_run = c2_p.add_run("45 Gandhi\u2013Nagar Lane,")
    br_run.add_break()
    c2_p.add_run("Tambaram\t600045.")

    buf = io.BytesIO()
    d.save(buf)

    up = test_client.post(
        "/api/v1/documents/upload",
        files={
            "file": (
                "split_addresses.docx",
                buf.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert up.status_code == 200
    doc_id = up.json()["document"]["id"]
    assert test_client.post(f"/api/v1/documents/{doc_id}/extract").status_code == 200

    dets = test_client.post(f"/api/v1/documents/{doc_id}/scan", json={}).json()["detections"]
    addr_dets = [det for det in dets if det["category"] == "address"]
    assert len(addr_dets) == 4
    assert any(det["category"] == "email" for det in dets)

    for det in dets:
        test_client.patch(
            f"/api/v1/documents/{doc_id}/detections/{det['id']}",
            json={"status": "approved"},
        )

    red = test_client.post(f"/api/v1/documents/{doc_id}/redact", json={"strip_metadata": True})
    assert red.status_code == 200, red.text
    assert red.json()["redacted_regions_count"] >= 5

    ver = test_client.post(f"/api/v1/documents/{doc_id}/verify").json()
    assert ver["status"] == "Verified", ver
    assert ver["download_allowed"] is True

    dl = test_client.get(f"/api/v1/documents/{doc_id}/redacted/download")
    assert dl.status_code == 200
    out_doc = docx.Document(io.BytesIO(dl.content))
    body_text = "\n".join(p.text for p in out_doc.paragraphs)
    table_text = "\n".join(c.text for row in out_doc.tables[0].rows for c in row.cells)
    full_out = f"{body_text}\n{table_text}"

    assert "Office Record" in out_doc.paragraphs[0].text
    assert out_doc.paragraphs[0].runs[0].bold is True
    assert "Branch Office" in table_text
    assert "Dispatch Hub" in table_text
    assert "Regional Depot" in table_text
    assert "Nehru" not in full_out and "600020" not in full_out
    assert "Mount Road" not in full_out and "600032" not in full_out
    assert "Velachery Main Road" not in full_out and "600042" not in full_out
    assert "Gandhi" not in full_out and "Tambaram" not in full_out and "600045" not in full_out
    assert "docx.verify@example.com" not in full_out
    assert "[REDACTED_ADDRESS]" in full_out
    assert "[REDACTED_EMAIL]" in full_out


def test_docx_unmatchable_detection_raises_actionable_manual_review_error(tmp_path: Path):
    from app.models.document import DetectionRecord
    from app.services.protection.redactor import RedactionError, _redact_docx

    src = tmp_path / "sample.docx"
    d = docx.Document()
    d.add_paragraph("Clean corporate summary with no matching street.")
    d.save(src)

    unmatched = DetectionRecord(
        id="det-missing-1",
        document_id="doc-missing-1",
        category="address",
        label="Physical Address (PIN Heuristic)",
        value_masked="99 U****0099",
        raw_value="99 Unreachable Street, Chennai 600099",
        page_number=1,
        start_offset=0,
        end_offset=37,
        location="Page 1, chars 0-37",
        confidence=0.70,
        risk_level="medium",
        detection_method="contextual_heuristic",
        needs_review=0,
        status="approved",
    )

    with pytest.raises(RedactionError) as exc_info:
        _redact_docx(src, tmp_path, "doc-missing-1", [unmatched], strip_metadata=True)

    msg = str(exc_info.value)
    assert "Manual review required" in msg
    assert "Physical Address (PIN Heuristic)" in msg
    assert "Human Review Queue" in msg


def test_docx_legacy_pipe_delimited_pin_heuristic_preserves_label_and_verifies(tmp_path: Path):
    """
    Reproduces the exact persisted-DB failure shape where Physical Address (PIN Heuristic)
    captured 'Address | <street, city PIN>' across a 2-column DOCX table row.
    """
    import docx as _docx
    from app.core.security import compute_sha256_bytes
    from app.models.document import DetectionRecord
    from app.services.protection.redactor import _redact_docx
    from app.services.verification.verifier import verify_protected_document

    src = tmp_path / "legacy_table.docx"
    d = _docx.Document()
    tbl = d.add_table(rows=1, cols=2)
    tbl.cell(0, 0).text = "Address"
    tbl.cell(0, 1).text = "No. 24 Cathedral Road, Gopalapuram, Chennai 600086"
    d.save(src)
    orig_sha = compute_sha256_bytes(src.read_bytes())

    stale_det = DetectionRecord(
        id="det-legacy-pipe",
        document_id="doc-legacy-pipe",
        category="address",
        label="Physical Address (PIN Heuristic)",
        value_masked="Addr****0086",
        raw_value="Address | No. 24 Cathedral Road, Gopalapuram, Chennai 600086",
        page_number=1,
        start_offset=0,
        end_offset=60,
        location="Page 1, chars 0-60",
        confidence=0.70,
        risk_level="medium",
        detection_method="contextual_heuristic",
        needs_review=0,
        status="approved",
    )

    res = _redact_docx(src, tmp_path, "doc-legacy-pipe", [stale_det], strip_metadata=True)
    assert res.redacted_regions_count == 1

    out_doc = _docx.Document(str(res.output_path))
    assert out_doc.tables[0].cell(0, 0).text.strip() == "Address"
    assert out_doc.tables[0].cell(0, 1).text.strip() == "[REDACTED_ADDRESS]"

    ver = verify_protected_document(
        extension="docx",
        original_path=src,
        expected_original_sha256=orig_sha,
        protected_path=res.output_path,
        detections=[stale_det],
        expected_pages_redacted=[1],
        expected_regions_count=res.redacted_regions_count,
        extraction_pages=[],
    )
    assert ver.overall_status == "Verified", ver.failure_reasons
