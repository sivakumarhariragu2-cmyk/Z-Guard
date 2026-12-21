import os
from pathlib import Path
from typing import List
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_BACKEND_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    app_name: str = "Z-Guard Enterprise API"
    app_version: str = "0.1.0"
    database_url: str = "sqlite:///./zguard.db"
    storage_dir: str = "./storage"
    model_cache_dir: str = ""
    allow_model_download: bool = False
    enable_external_translation_fallback: bool = True
    mymemory_timeout_seconds: float = 15.0
    max_upload_mb: int = 25
    allowed_extensions: str = "pdf,docx,png,jpg,jpeg,txt,csv,json,md"
    cors_origins: str = (
        "http://localhost:5173,http://127.0.0.1:5173,https://z-guard-frontend-nine.vercel.app"
    )
    cors_origin_regex: str = r"^https://z-guard-frontend(?:-[a-z0-9-]+)?\.vercel\.app$"
    sarvam_api_key: str = Field(default="", validation_alias="SARVAM_API_KEY", repr=False)
    sarvam_base_url: str = "https://api.sarvam.ai"
    sarvam_timeout_seconds: float = 30.0
    sarvam_poll_interval_seconds: float = 0.75
    sarvam_max_polls: int = 60

    model_config = SettingsConfigDict(
        env_prefix="ZGUARD_",
        env_file=str(_BACKEND_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def allowed_extension_set(self) -> set[str]:
        return {ext.strip().lower() for ext in self.allowed_extensions.split(",") if ext.strip()}

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def resolved_storage_path(self) -> Path:
        path = Path(self.storage_dir).resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def resolved_easyocr_cache_dir(self) -> Path:
        backend_root = Path(__file__).resolve().parents[2]
        local_cache = backend_root / ".ocr_cache"
        if (local_cache / "tamil.pth").exists() and (local_cache / "craft_mlt_25k.pth").exists():
            return local_cache

        bundled = Path("/opt/zguard-models/easyocr")
        if (bundled / "tamil.pth").exists() and (bundled / "craft_mlt_25k.pth").exists():
            return bundled

        if self.model_cache_dir and self.model_cache_dir.strip():
            return Path(self.model_cache_dir.strip()).resolve() / "easyocr"

        env_easyocr = os.environ.get("EASYOCR_MODULE_PATH", "").strip()
        if env_easyocr:
            return Path(env_easyocr).resolve() / "model"

        return Path.home() / ".EasyOCR" / "model"

    @property
    def resolved_hf_hub_cache_dir(self) -> Path:
        env_hub = os.environ.get("HF_HUB_CACHE", "").strip()
        if env_hub:
            return Path(env_hub).resolve()

        env_hf_home = os.environ.get("HF_HOME", "").strip()
        if env_hf_home:
            return Path(env_hf_home).resolve() / "hub"

        if self.model_cache_dir and self.model_cache_dir.strip():
            return Path(self.model_cache_dir.strip()).resolve() / "huggingface" / "hub"

        bundled = Path("/opt/zguard-models/huggingface/hub")
        if bundled.exists():
            return bundled

        return Path.home() / ".cache" / "huggingface" / "hub"

    @property
    def is_sarvam_configured(self) -> bool:
        return bool(self.sarvam_api_key and self.sarvam_api_key.strip())


def get_settings() -> Settings:
    """Load fresh Settings so key rotation in backend/.env takes effect without code edits."""
    return Settings()
