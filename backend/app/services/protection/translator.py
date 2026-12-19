from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Dict, List, Tuple

from app.core.config import get_settings
from app.services.extraction.language import detect_scripts
from app.services.protection.masking import MaskedPage

SUPPORTED_TARGET_LANGUAGES = {
    "en": "English",
    "ta": "Tamil",
}

_EN_TO_DRA_REPO = "Helsinki-NLP/opus-mt-en-dra"
_DRA_TO_EN_REPO = "Helsinki-NLP/opus-mt-dra-en"
_PLACEHOLDER_RE = re.compile(r"(\[[A-Z0-9_]+\])")


class UnsupportedLanguageError(ValueError):
    """Raised when the requested target language is not supported."""


class TranslationNotConfiguredError(RuntimeError):
    """Raised when no genuine translation provider/model is configured."""


@dataclass
class TranslatedPageResult:
    page_number: int
    translated_text: str
    placeholders_preserved: int


@dataclass
class TranslationResult:
    provider: str
    source_scripts: List[str]
    target_language: str
    target_language_name: str
    pages: List[TranslatedPageResult]
    full_translated_text: str
    placeholders_preserved: int
    limitation_note: str | None = None


class TranslationProvider(ABC):
    name: str = "base"

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if a genuine neural/API translation provider is configured."""

    @abstractmethod
    def translate_pages(
        self,
        masked_pages: List[MaskedPage],
        target_language: str,
    ) -> TranslationResult:
        """Translate already-masked pages while preserving placeholders."""


class LocalProtectedTranslationProvider(TranslationProvider):
    """
    Offline CPU-compatible neural translation provider using cached HuggingFace
    MarianMT models (Helsinki-NLP/opus-mt-en-dra & opus-mt-dra-en).
    Operates strictly on masked text and preserves [REDACTED_*] placeholders.
    """

    name = "marian_offline_en_ta"
    _loaded_models: Dict[str, Tuple[object, object]] = {}

    def _hf_cache_dir(self) -> Path:
        return get_settings().resolved_hf_hub_cache_dir

    def _is_repo_cached(self, repo_id: str) -> bool:
        folder = f"models--{repo_id.replace('/', '--')}"
        return (self._hf_cache_dir() / folder).exists()

    def is_configured(self) -> bool:
        try:
            import torch  # noqa: F401
            import transformers  # noqa: F401
        except ImportError:
            return False
        settings = get_settings()
        return (
            self._is_repo_cached(_EN_TO_DRA_REPO) and self._is_repo_cached(_DRA_TO_EN_REPO)
        ) or bool(settings.allow_model_download)

    def _get_model(self, repo_id: str):
        if repo_id not in LocalProtectedTranslationProvider._loaded_models:
            from transformers import MarianMTModel, MarianTokenizer

            hub_dir = self._hf_cache_dir()
            hub_dir.mkdir(parents=True, exist_ok=True)
            local_only = not (
                bool(get_settings().allow_model_download) and not self._is_repo_cached(repo_id)
            )
            tok = MarianTokenizer.from_pretrained(
                repo_id,
                cache_dir=str(hub_dir),
                local_files_only=local_only,
            )
            mod = MarianMTModel.from_pretrained(
                repo_id,
                cache_dir=str(hub_dir),
                local_files_only=local_only,
            )
            LocalProtectedTranslationProvider._loaded_models[repo_id] = (tok, mod)
        return LocalProtectedTranslationProvider._loaded_models[repo_id]

    def _translate_line(self, line: str, repo_id: str, prefix: str = "") -> str:
        if not line.strip():
            return line

        parts = _PLACEHOLDER_RE.split(line)
        tokenizer, model = self._get_model(repo_id)

        out_parts: List[str] = []
        for part in parts:
            if not part:
                continue
            if _PLACEHOLDER_RE.fullmatch(part):
                # Preserve masking placeholder verbatim
                out_parts.append(part)
                continue
            if not part.strip():
                out_parts.append(part)
                continue

            leading_ws = part[: len(part) - len(part.lstrip())]
            trailing_ws = part[len(part.rstrip()) :]
            core = part.strip()

            batch = tokenizer([f"{prefix}{core}"], return_tensors="pt", padding=True, truncation=True)
            generated = model.generate(**batch, max_new_tokens=256)
            decoded = tokenizer.batch_decode(generated, skip_special_tokens=True)[0].strip()
            out_parts.append(f"{leading_ws}{decoded}{trailing_ws}")

        return "".join(out_parts)

    def translate_pages(
        self,
        masked_pages: List[MaskedPage],
        target_language: str,
    ) -> TranslationResult:
        lang = target_language.strip().lower()
        if lang not in SUPPORTED_TARGET_LANGUAGES:
            raise UnsupportedLanguageError(
                f"Unsupported target language '{target_language}'. Supported: {', '.join(sorted(SUPPORTED_TARGET_LANGUAGES))}."
            )

        if not self.is_configured():
            raise TranslationNotConfiguredError("Translation provider not configured")

        combined_source = "\n".join(p.text for p in masked_pages)
        if not combined_source.strip():
            raise ValueError("Cannot translate empty extracted text.")

        scripts = detect_scripts(combined_source)
        is_tamil_only = "Tamil" in scripts and "Latin" not in scripts
        is_english_only = "Latin" in scripts and "Tamil" not in scripts

        if lang == "ta":
            if is_tamil_only:
                raise ValueError("Source document is already in Tamil.")
            repo_id = _EN_TO_DRA_REPO
            prefix = ">>tam<< "
        else:
            if is_english_only:
                raise ValueError("Source document is already in English.")
            repo_id = _DRA_TO_EN_REPO
            prefix = ""

        translated_pages: List[TranslatedPageResult] = []
        for p in masked_pages:
            lines = p.text.splitlines()
            translated_lines: List[str] = []
            for ln in lines:
                ln_scripts = detect_scripts(_PLACEHOLDER_RE.sub("", ln))
                if lang == "ta" and "Latin" not in ln_scripts:
                    # Preserve lines that are already Tamil or numeric/placeholders
                    translated_lines.append(ln)
                elif lang == "en" and "Tamil" not in ln_scripts:
                    # Preserve lines that are already English or numeric/placeholders
                    translated_lines.append(ln)
                else:
                    translated_lines.append(self._translate_line(ln, repo_id, prefix))
            out_text = "\n".join(translated_lines)
            translated_pages.append(
                TranslatedPageResult(
                    page_number=p.page_number,
                    translated_text=out_text,
                    placeholders_preserved=p.replacements_applied,
                )
            )

        full_text = "\n\n".join(
            f"--- Page {p.page_number} ---\n{p.translated_text}" for p in translated_pages
        )

        # Guard: never claim translation succeeded if output prose is unchanged
        source_norm = _PLACEHOLDER_RE.sub("", combined_source).strip()
        output_prose = "\n".join(p.translated_text for p in translated_pages)
        output_norm = _PLACEHOLDER_RE.sub("", output_prose).strip()
        if source_norm == output_norm:
            raise RuntimeError("Translation produced unchanged output.")

        total_placeholders = sum(p.replacements_applied for p in masked_pages)
        return TranslationResult(
            provider=self.name,
            source_scripts=scripts,
            target_language=lang,
            target_language_name=SUPPORTED_TARGET_LANGUAGES[lang],
            pages=translated_pages,
            full_translated_text=full_text,
            placeholders_preserved=total_placeholders,
            limitation_note="Private Offline Translation: Translates your document locally without sending its contents to an external translation service.",
        )
