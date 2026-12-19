from pathlib import Path
from sqlalchemy import text

from app.core.config import Settings
from app.database.session import create_db_engine
from app.services.ocr.easyocr_tamil_provider import EasyOcrTamilProvider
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
