from pathlib import Path
from fastapi.testclient import TestClient
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, get_settings
from app.database.session import Base, create_db_engine, get_db
from app.main import create_app
from app.services.ocr.easyocr_tamil_provider import EasyOcrTamilProvider
from app.services.ocr.rapidocr_provider import RapidOcrProvider
from app.services.ocr.router import OcrRouter
from app.services.ocr.trocr_handwriting_provider import TrOcrHandwritingProvider
from app.services.protection.translator import LocalProtectedTranslationProvider


def test_sqlite_engine_creates_missing_parent_directory(tmp_path: Path):
    db_file = tmp_path / "persistent_disk" / "nested" / "zguard.db"
    assert not db_file.parent.exists()

    engine = create_db_engine(f"sqlite:///{db_file}")
    with engine.connect() as conn:
        mode = conn.execute(text("PRAGMA journal_mode")).scalar_one()
    engine.dispose()

    assert db_file.parent.exists()
    assert str(mode).lower() == "wal"


def test_ocr_providers_initialize_lazily_and_fallback_on_init_failure(monkeypatch):
    monkeypatch.setattr(RapidOcrProvider, "_engine", None)
    monkeypatch.setattr(EasyOcrTamilProvider, "_reader", None)

    # Instantiating router/providers must NOT eagerly initialize OCR models
    router = OcrRouter()
    assert RapidOcrProvider._engine is None
    assert EasyOcrTamilProvider._reader is None

    def _boom(_self):
        raise RuntimeError("ONNX weights missing")

    monkeypatch.setattr(RapidOcrProvider, "_get_engine", _boom)

    sample = np.full((80, 220, 3), 255, dtype=np.uint8)
    direct = RapidOcrProvider().recognize(sample)
    assert direct.text == ""
    assert direct.needs_review is True
    assert any("RapidOCR could not initialize" in w for w in direct.warnings)

    # Router catches RapidOCR failure, preserves warning, and falls back to other available providers
    from app.services.ocr.base import OcrProvider, OcrResult

    class _StubFallback(OcrProvider):
        name = "tesseract"

        def is_available(self) -> bool:
            return True

        def recognize(self, image_rgb: np.ndarray) -> OcrResult:
            return OcrResult(engine=self.name, text="FALLBACK TEXT", average_confidence=0.82)

    router.tesseract = _StubFallback()
    monkeypatch.setattr(router.tamil, "is_available", lambda: False)
    monkeypatch.setattr(router.trocr, "is_available", lambda: False)

    res = router.run_ocr(sample)
    assert res.text == "FALLBACK TEXT"
    assert res.engine == "tesseract"
    assert any("RapidOCR could not initialize" in w for w in res.warnings)

    # When no fallback produces text, never report fake success
    class _EmptyFallback(OcrProvider):
        name = "tesseract"

        def is_available(self) -> bool:
            return False

        def recognize(self, image_rgb: np.ndarray) -> OcrResult:
            return OcrResult(engine=self.name, text="", needs_review=True)

    router.tesseract = _EmptyFallback()
    empty_res = router.run_ocr(sample)
    assert empty_res.text == ""
    assert empty_res.needs_review is True
    assert any("RapidOCR could not initialize" in w for w in empty_res.warnings)


def test_model_cache_resolution_uses_persistent_model_cache_dir(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("HF_HOME", raising=False)
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)
    monkeypatch.delenv("EASYOCR_MODULE_PATH", raising=False)

    cache_root = tmp_path / "data" / "models"
    settings = Settings(model_cache_dir=str(cache_root), allow_model_download=False)

    assert settings.resolved_hf_hub_cache_dir == cache_root.resolve() / "huggingface" / "hub"
    easy_dir = settings.resolved_easyocr_cache_dir
    # Resolves either local workspace backend/.ocr_cache if pre-populated or persistent cache_root/easyocr
    assert easy_dir.name in {".ocr_cache", "easyocr"}

    assert isinstance(EasyOcrTamilProvider().is_available(), bool)
    assert isinstance(TrOcrHandwritingProvider().is_available(), bool)
    assert isinstance(LocalProtectedTranslationProvider().is_configured(), bool)


def test_dockerfile_does_not_initialize_or_download_ocr_or_ai_models():
    dockerfile = Path(__file__).resolve().parents[1] / "Dockerfile"
    content = dockerfile.read_text(encoding="utf-8")
    forbidden_build_patterns = [
        "RapidOCR(",
        "easyocr.Reader(",
        "from_pretrained(",
        "download_enabled=True",
        "TrOCRProcessor",
        "MarianMTModel",
        "PRELOAD_EASYOCR_TAMIL=1",
    ]
    for pattern in forbidden_build_patterns:
        assert pattern not in content, f"Dockerfile must not initialize/download models: {pattern}"


def test_dockerfile_includes_required_runtime_libraries_and_prefers_headless_opencv():
    backend_dir = Path(__file__).resolve().parents[1]
    dockerfile = (backend_dir / "Dockerfile").read_text(encoding="utf-8")
    reqs = (backend_dir / "requirements.txt").read_text(encoding="utf-8").splitlines()

    for pkg in ("libgl1", "libglib2.0-0", "libgomp1", "fonts-noto-core", "tesseract-ocr"):
        assert pkg in dockerfile, f"Missing required runtime system package in Dockerfile: {pkg}"

    assert "--no-install-recommends" in dockerfile
    assert "opencv-python-headless" in dockerfile
    assert any(line.strip().startswith("opencv-python-headless") for line in reqs)
    assert not any(line.strip().startswith("opencv-python==") or line.strip().startswith("opencv-python>") for line in reqs)


def test_backend_starts_and_falls_back_cleanly_without_easyocr_tamil_weights(
    tmp_path: Path, monkeypatch
):
    empty_cache = tmp_path / "empty_easyocr"
    empty_cache.mkdir(parents=True, exist_ok=True)
    test_settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'zguard.db'}",
        storage_dir=str(tmp_path / "storage"),
        model_cache_dir=str(tmp_path / "models"),
        allow_model_download=False,
    )

    monkeypatch.setattr(
        "app.services.ocr.easyocr_tamil_provider.get_settings",
        lambda: test_settings,
    )
    monkeypatch.setattr(
        Settings,
        "resolved_easyocr_cache_dir",
        property(lambda self: empty_cache),
    )

    provider = EasyOcrTamilProvider()
    assert provider.is_available() is False

    # Direct provider call must not silently download and must provide an actionable warning
    blank = np.full((64, 160, 3), 255, dtype=np.uint8)
    direct = provider.recognize(blank)
    assert direct.needs_review is True
    assert direct.text == ""
    assert any("ZGUARD_ALLOW_MODEL_DOWNLOAD=false" in w for w in direct.warnings)

    # Router preserves RapidOCR while returning actionable EasyOCR unavailability warning
    img = Image.new("RGB", (520, 140), "white")
    draw = ImageDraw.Draw(img)
    draw.text((24, 42), "ZGUARD PUBLIC DOC 2026", fill="black", font=ImageFont.load_default(size=28))
    router_res = OcrRouter().run_ocr(np.array(img))
    assert "rapidocr" in router_res.engine or "trocr" in router_res.engine
    assert "ZGUARD" in router_res.text.upper()
    assert any("EasyOCR Tamil model weights" in w for w in router_res.warnings)

    # Health endpoint and FastAPI startup still succeed cleanly
    engine = create_engine(
        test_settings.database_url, connect_args={"check_same_thread": False}, future=True
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
    Base.metadata.create_all(bind=engine)
    app = create_app()

    def _override_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    monkeypatch.setattr("app.api.routes.health.get_settings", lambda: test_settings)

    with TestClient(app) as client:
        res = client.get("/api/v1/health")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"
        assert body["engines"]["easyocr_tamil"] is False
        assert body["engines"]["rapidocr"] is True

    engine.dispose()
