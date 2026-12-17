import importlib.util
from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.schemas.document import EngineAvailability, HealthResponse
from app.services.ocr.easyocr_tamil_provider import EasyOcrTamilProvider
from app.services.ocr.trocr_handwriting_provider import TrOcrHandwritingProvider

router = APIRouter(tags=["Health"])


def _has_module(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


@router.get("/health", response_model=HealthResponse)
def health_check(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> HealthResponse:
    db_status = "connected"
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        db_status = "error"

    storage_path = settings.resolved_storage_path
    storage_status = "ready" if storage_path.exists() and storage_path.is_dir() else "unavailable"

    engines = EngineAvailability(
        pymupdf=_has_module("fitz"),
        python_docx=_has_module("docx"),
        pillow=_has_module("PIL"),
        rapidocr=_has_module("rapidocr_onnxruntime"),
        easyocr_tamil=EasyOcrTamilProvider().is_available(),
        trocr_handwritten=TrOcrHandwritingProvider().is_available(),
        tesseract=_has_module("pytesseract"),
        paddleocr=_has_module("paddleocr"),
        sarvam_doc_ai=settings.is_sarvam_configured,
    )

    return HealthResponse(
        status="ok" if db_status == "connected" and storage_status == "ready" else "degraded",
        version=settings.app_version,
        database=db_status,
        storage=storage_status,
        engines=engines,
        sarvam_configured=settings.is_sarvam_configured,
    )
