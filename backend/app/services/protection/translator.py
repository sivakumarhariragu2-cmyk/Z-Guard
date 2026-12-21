from abc import ABC, abstractmethod
from dataclasses import dataclass
import logging
from pathlib import Path
import re
from typing import Callable, Dict, List, Tuple

import httpx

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
_TAMIL_CHAR_RE = re.compile(r"[\u0B80-\u0BFF]")
_LATIN_CHAR_RE = re.compile(r"[A-Za-z]")
_MAX_EXTERNAL_CHUNKS = 150

# Prevent httpx/httpcore from logging full GET URLs containing ?q=... document text at INFO level
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


class UnsupportedLanguageError(ValueError):
    """Raised when the requested target language is not supported."""


class TranslationNotConfiguredError(RuntimeError):
    """Raised when no genuine translation provider/model is configured."""


class TranslationServiceError(RuntimeError):
    """Raised when an active translation provider fails (quota, network, timeout, incomplete)."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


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


def _split_text_chunks(text: str, max_utf8_bytes: int = 380) -> List[str]:
    """
    Split prose into safe UTF-8 byte-bounded chunks for external API limits (~500 bytes),
    preferring sentence boundaries and falling back to whitespace boundaries.
    """
    clean = text.strip()
    if not clean:
        return []
    if len(clean.encode("utf-8")) <= max_utf8_bytes:
        return [clean]

    sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", clean) if s.strip()]
    chunks: List[str] = []
    cur = ""

    def _flush_word_split(long_part: str) -> None:
        words = long_part.split(" ")
        wbuf = ""
        for w in words:
            if not w:
                continue
            cand = f"{wbuf} {w}".strip() if wbuf else w
            if len(cand.encode("utf-8")) <= max_utf8_bytes:
                wbuf = cand
            else:
                if wbuf:
                    chunks.append(wbuf)
                # If a single word exceeds byte limit, slice by character safely
                if len(w.encode("utf-8")) > max_utf8_bytes:
                    piece = ""
                    for ch in w:
                        if len((piece + ch).encode("utf-8")) > max_utf8_bytes:
                            if piece:
                                chunks.append(piece)
                            piece = ch
                        else:
                            piece += ch
                    wbuf = piece
                else:
                    wbuf = w
        if wbuf:
            chunks.append(wbuf)

    for sent in sentences:
        cand = f"{cur} {sent}".strip() if cur else sent
        if len(cand.encode("utf-8")) <= max_utf8_bytes:
            cur = cand
        else:
            if cur:
                chunks.append(cur)
                cur = ""
            if len(sent.encode("utf-8")) <= max_utf8_bytes:
                cur = sent
            else:
                _flush_word_split(sent)
    if cur:
        chunks.append(cur)
    return chunks


def _translate_line_preserving_placeholders(
    line: str,
    translate_core_fn: Callable[[str], str],
) -> str:
    if not line.strip():
        return line

    parts = _PLACEHOLDER_RE.split(line)
    out_parts: List[str] = []
    for part in parts:
        if not part:
            continue
        if _PLACEHOLDER_RE.fullmatch(part):
            out_parts.append(part)
            continue
        if not part.strip():
            out_parts.append(part)
            continue

        leading_ws = part[: len(part) - len(part.lstrip())]
        trailing_ws = part[len(part.rstrip()) :]
        core = part.strip()
        translated_core = translate_core_fn(core).strip()
        out_parts.append(f"{leading_ws}{translated_core}{trailing_ws}")

    return "".join(out_parts)


def _prepare_translation_direction(
    masked_pages: List[MaskedPage],
    target_language: str,
) -> Tuple[str, List[str], str]:
    lang = target_language.strip().lower()
    if lang not in SUPPORTED_TARGET_LANGUAGES:
        raise UnsupportedLanguageError(
            f"Unsupported target language '{target_language}'. Supported: {', '.join(sorted(SUPPORTED_TARGET_LANGUAGES))}."
        )

    combined_source = "\n".join(p.text for p in masked_pages)
    if not combined_source.strip():
        raise ValueError("Cannot translate empty extracted text.")

    scripts = detect_scripts(combined_source)
    is_tamil_only = "Tamil" in scripts and "Latin" not in scripts
    is_english_only = "Latin" in scripts and "Tamil" not in scripts

    if lang == "ta" and is_tamil_only:
        raise ValueError("Source document is already in Tamil.")
    if lang == "en" and is_english_only:
        raise ValueError("Source document is already in English.")

    return lang, scripts, combined_source


def _validate_translated_pages(
    masked_pages: List[MaskedPage],
    translated_pages: List[TranslatedPageResult],
    lang: str,
    combined_source: str,
) -> str:
    full_text = "\n\n".join(
        f"--- Page {p.page_number} ---\n{p.translated_text}" for p in translated_pages
    )

    # Verify every [REDACTED_*] placeholder sequence is preserved verbatim
    for src_page, out_page in zip(masked_pages, translated_pages):
        src_tokens = _PLACEHOLDER_RE.findall(src_page.text)
        out_tokens = _PLACEHOLDER_RE.findall(out_page.translated_text)
        if src_tokens != out_tokens:
            raise TranslationServiceError(
                "Incomplete translation: protected redaction placeholders were modified or dropped.",
                status_code=502,
            )

    source_norm = _PLACEHOLDER_RE.sub("", combined_source).strip()
    output_prose = "\n".join(p.translated_text for p in translated_pages)
    output_norm = _PLACEHOLDER_RE.sub("", output_prose).strip()
    if source_norm and source_norm == output_norm:
        raise TranslationServiceError("Translation produced unchanged output.", status_code=502)

    if lang == "ta" and _LATIN_CHAR_RE.search(source_norm) and not _TAMIL_CHAR_RE.search(output_norm):
        raise TranslationServiceError(
            "Incomplete translation: target Tamil text was not produced.",
            status_code=502,
        )
    if lang == "en" and _TAMIL_CHAR_RE.search(source_norm) and not _LATIN_CHAR_RE.search(output_norm):
        raise TranslationServiceError(
            "Incomplete translation: target English text was not produced.",
            status_code=502,
        )

    return full_text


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
        tokenizer, model = self._get_model(repo_id)

        def _translate_core(core: str) -> str:
            batch = tokenizer([f"{prefix}{core}"], return_tensors="pt", padding=True, truncation=True)
            generated = model.generate(**batch, max_new_tokens=256)
            return tokenizer.batch_decode(generated, skip_special_tokens=True)[0].strip()

        return _translate_line_preserving_placeholders(line, _translate_core)

    def translate_pages(
        self,
        masked_pages: List[MaskedPage],
        target_language: str,
    ) -> TranslationResult:
        if not self.is_configured():
            raise TranslationNotConfiguredError("Translation provider not configured")

        lang, scripts, combined_source = _prepare_translation_direction(masked_pages, target_language)
        repo_id = _EN_TO_DRA_REPO if lang == "ta" else _DRA_TO_EN_REPO
        prefix = ">>tam<< " if lang == "ta" else ""

        translated_pages: List[TranslatedPageResult] = []
        for p in masked_pages:
            translated_lines: List[str] = []
            for ln in p.text.splitlines():
                ln_scripts = detect_scripts(_PLACEHOLDER_RE.sub("", ln))
                if lang == "ta" and "Latin" not in ln_scripts:
                    translated_lines.append(ln)
                elif lang == "en" and "Tamil" not in ln_scripts:
                    translated_lines.append(ln)
                else:
                    translated_lines.append(self._translate_line(ln, repo_id, prefix))
            translated_pages.append(
                TranslatedPageResult(
                    page_number=p.page_number,
                    translated_text="\n".join(translated_lines),
                    placeholders_preserved=p.replacements_applied,
                )
            )

        full_text = _validate_translated_pages(masked_pages, translated_pages, lang, combined_source)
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


class MyMemoryTranslationProvider(TranslationProvider):
    """
    Free, zero-RAM external translation fallback using MyMemory's public GET API.
    Strictly translates already-masked prose while keeping [REDACTED_*] placeholders local.
    """

    name = "mymemory_free_en_ta"
    ENDPOINT = "https://api.mymemory.translated.net/get"

    def is_configured(self) -> bool:
        return bool(get_settings().enable_external_translation_fallback)

    def _translate_chunk(self, chunk: str, langpair: str, client: httpx.Client) -> str:
        try:
            resp = client.get(
                self.ENDPOINT,
                params={"q": chunk, "langpair": langpair},
            )
        except httpx.TimeoutException as exc:
            raise TranslationServiceError(
                "Translation provider timed out. Please try again.",
                status_code=504,
            ) from exc
        except httpx.RequestError as exc:
            raise TranslationServiceError(
                "Network unavailable while contacting translation provider.",
                status_code=503,
            ) from exc

        if resp.status_code == 429:
            raise TranslationServiceError(
                "Daily API quota exceeded for external translation. Please try again later.",
                status_code=429,
            )
        if resp.status_code >= 500:
            raise TranslationServiceError(
                "Translation provider unavailable. Please try again later.",
                status_code=503,
            )
        if resp.status_code != 200:
            raise TranslationServiceError(
                f"Translation provider returned unexpected status {resp.status_code}.",
                status_code=502,
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise TranslationServiceError(
                "Translation provider returned malformed response.",
                status_code=502,
            ) from exc

        resp_status = int(payload.get("responseStatus") or 200)
        resp_details = str(payload.get("responseDetails") or "")
        translated = str((payload.get("responseData") or {}).get("translatedText") or "").strip()

        upper_details = resp_details.upper()
        upper_trans = translated.upper()
        if (
            resp_status == 429
            or "MYMEMORY WARNING" in upper_trans
            or "QUOTA" in upper_details
            or "LIMIT" in upper_details
        ):
            raise TranslationServiceError(
                "Daily API quota exceeded for external translation. Please try again later.",
                status_code=429,
            )

        if resp_status != 200:
            raise TranslationServiceError(
                "Translation provider unavailable.",
                status_code=503,
            )

        if not translated:
            raise TranslationServiceError(
                "Incomplete translation returned by translation provider.",
                status_code=502,
            )

        return translated

    def _translate_core(
        self,
        core: str,
        langpair: str,
        client: httpx.Client,
        chunk_budget: list[int],
    ) -> str:
        chunks = _split_text_chunks(core, max_utf8_bytes=380)
        if not chunks:
            return core
        chunk_budget[0] += len(chunks)
        if chunk_budget[0] > _MAX_EXTERNAL_CHUNKS:
            raise TranslationServiceError(
                "Document exceeds external translation size limit. Please translate fewer pages or use offline mode.",
                status_code=413,
            )
        return " ".join(self._translate_chunk(ch, langpair, client) for ch in chunks)

    def translate_pages(
        self,
        masked_pages: List[MaskedPage],
        target_language: str,
    ) -> TranslationResult:
        if not self.is_configured():
            raise TranslationNotConfiguredError("Translation provider not configured")

        lang, scripts, combined_source = _prepare_translation_direction(masked_pages, target_language)
        langpair = "en|ta" if lang == "ta" else "ta|en"
        timeout = float(get_settings().mymemory_timeout_seconds)
        chunk_budget = [0]

        translated_pages: List[TranslatedPageResult] = []
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            for p in masked_pages:
                translated_lines: List[str] = []
                for ln in p.text.splitlines():
                    ln_scripts = detect_scripts(_PLACEHOLDER_RE.sub("", ln))
                    if lang == "ta" and "Latin" not in ln_scripts:
                        translated_lines.append(ln)
                    elif lang == "en" and "Tamil" not in ln_scripts:
                        translated_lines.append(ln)
                    else:
                        translated_lines.append(
                            _translate_line_preserving_placeholders(
                                ln,
                                lambda core: self._translate_core(core, langpair, client, chunk_budget),
                            )
                        )
                translated_pages.append(
                    TranslatedPageResult(
                        page_number=p.page_number,
                        translated_text="\n".join(translated_lines),
                        placeholders_preserved=p.replacements_applied,
                    )
                )

        full_text = _validate_translated_pages(masked_pages, translated_pages, lang, combined_source)
        total_placeholders = sum(p.replacements_applied for p in masked_pages)
        return TranslationResult(
            provider=self.name,
            source_scripts=scripts,
            target_language=lang,
            target_language_name=SUPPORTED_TARGET_LANGUAGES[lang],
            pages=translated_pages,
            full_translated_text=full_text,
            placeholders_preserved=total_placeholders,
            limitation_note=(
                "Free External Translation Fallback (MyMemory): Only [REDACTED_*]-masked prose is "
                "transmitted; original sensitive values are never sent."
            ),
        )


class SarvamTranslationProvider(TranslationProvider):
    """
    Sarvam Mayura external translation provider (`mayura:v1`) reusing SARVAM_API_KEY.
    Strictly translates already-masked prose while keeping [REDACTED_*] placeholders local.
    """

    name = "sarvam_mayura_en_ta"

    def is_configured(self) -> bool:
        settings = get_settings()
        return bool(settings.enable_external_translation_fallback and settings.is_sarvam_configured)

    def _translate_chunk(
        self,
        chunk: str,
        source_code: str,
        target_code: str,
        client: httpx.Client,
        endpoint: str,
        api_key: str,
    ) -> str:
        try:
            resp = client.post(
                endpoint,
                headers={
                    "api-subscription-key": api_key,
                    "Content-Type": "application/json",
                },
                json={
                    "input": chunk,
                    "source_language_code": source_code,
                    "target_language_code": target_code,
                    "model": "mayura:v1",
                },
            )
        except httpx.TimeoutException as exc:
            raise TranslationServiceError(
                "Sarvam translation provider timed out.",
                status_code=504,
            ) from exc
        except httpx.RequestError as exc:
            raise TranslationServiceError(
                "Network unavailable while contacting Sarvam translation provider.",
                status_code=503,
            ) from exc

        if resp.status_code in {401, 403}:
            raise TranslationServiceError(
                "Sarvam translation access denied or API key unauthorized.",
                status_code=resp.status_code,
            )
        if resp.status_code == 402:
            raise TranslationServiceError(
                "Sarvam translation credits exhausted.",
                status_code=402,
            )
        if resp.status_code == 429:
            raise TranslationServiceError(
                "Sarvam translation rate limit or quota exceeded.",
                status_code=429,
            )
        if resp.status_code >= 500:
            raise TranslationServiceError(
                "Sarvam translation service unavailable.",
                status_code=503,
            )
        if resp.status_code != 200:
            raise TranslationServiceError(
                f"Sarvam translation returned unexpected status {resp.status_code}.",
                status_code=502,
            )

        try:
            payload = resp.json()
        except ValueError as exc:
            raise TranslationServiceError(
                "Sarvam translation returned malformed response.",
                status_code=502,
            ) from exc

        translated = str(payload.get("translated_text") or "").strip()
        if not translated:
            raise TranslationServiceError(
                "Incomplete translation returned by Sarvam translation provider.",
                status_code=502,
            )
        return translated

    def _translate_core(
        self,
        core: str,
        source_code: str,
        target_code: str,
        client: httpx.Client,
        endpoint: str,
        api_key: str,
        chunk_budget: list[int],
    ) -> str:
        chunks = _split_text_chunks(core, max_utf8_bytes=800)
        if not chunks:
            return core
        chunk_budget[0] += len(chunks)
        if chunk_budget[0] > _MAX_EXTERNAL_CHUNKS:
            raise TranslationServiceError(
                "Document exceeds external translation size limit. Please translate fewer pages or use offline mode.",
                status_code=413,
            )
        return " ".join(
            self._translate_chunk(ch, source_code, target_code, client, endpoint, api_key)
            for ch in chunks
        )

    def translate_pages(
        self,
        masked_pages: List[MaskedPage],
        target_language: str,
    ) -> TranslationResult:
        if not self.is_configured():
            raise TranslationNotConfiguredError("Translation provider not configured")

        lang, scripts, combined_source = _prepare_translation_direction(masked_pages, target_language)
        source_code = "en-IN" if lang == "ta" else "ta-IN"
        target_code = "ta-IN" if lang == "ta" else "en-IN"

        settings = get_settings()
        api_key = settings.sarvam_api_key.strip()
        endpoint = f"{settings.sarvam_base_url.rstrip('/')}/translate"
        timeout = float(settings.sarvam_timeout_seconds)
        chunk_budget = [0]

        translated_pages: List[TranslatedPageResult] = []
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            for p in masked_pages:
                translated_lines: List[str] = []
                for ln in p.text.splitlines():
                    ln_scripts = detect_scripts(_PLACEHOLDER_RE.sub("", ln))
                    if lang == "ta" and "Latin" not in ln_scripts:
                        translated_lines.append(ln)
                    elif lang == "en" and "Tamil" not in ln_scripts:
                        translated_lines.append(ln)
                    else:
                        translated_lines.append(
                            _translate_line_preserving_placeholders(
                                ln,
                                lambda core: self._translate_core(
                                    core, source_code, target_code, client, endpoint, api_key, chunk_budget
                                ),
                            )
                        )
                translated_pages.append(
                    TranslatedPageResult(
                        page_number=p.page_number,
                        translated_text="\n".join(translated_lines),
                        placeholders_preserved=p.replacements_applied,
                    )
                )

        full_text = _validate_translated_pages(masked_pages, translated_pages, lang, combined_source)
        total_placeholders = sum(p.replacements_applied for p in masked_pages)
        return TranslationResult(
            provider=self.name,
            source_scripts=scripts,
            target_language=lang,
            target_language_name=SUPPORTED_TARGET_LANGUAGES[lang],
            pages=translated_pages,
            full_translated_text=full_text,
            placeholders_preserved=total_placeholders,
            limitation_note=(
                "Sarvam Mayura Translation: Only [REDACTED_*]-masked prose is transmitted; "
                "original sensitive values are never sent."
            ),
        )


class AutoProtectedTranslationProvider(TranslationProvider):
    """
    Provider priority:
    1. Offline MarianMT when local models/downloads are enabled.
    2. Sarvam Mayura (`mayura:v1`) when SARVAM_API_KEY is configured.
    3. Free MyMemory fallback when Sarvam is unconfigured or fails/reaches quota.
    """

    name = "auto_en_ta"

    def __init__(self) -> None:
        self.primary = LocalProtectedTranslationProvider()
        self.sarvam = SarvamTranslationProvider()
        self.fallback = MyMemoryTranslationProvider()

    def active_provider(self) -> TranslationProvider:
        if self.primary.is_configured():
            return self.primary
        if self.sarvam.is_configured():
            return self.sarvam
        if self.fallback.is_configured():
            return self.fallback
        raise TranslationNotConfiguredError("Translation provider not configured")

    def uses_external_fallback(self) -> bool:
        return (not self.primary.is_configured()) and (
            self.sarvam.is_configured() or self.fallback.is_configured()
        )

    def is_configured(self) -> bool:
        return (
            self.primary.is_configured()
            or self.sarvam.is_configured()
            or self.fallback.is_configured()
        )

    def translate_pages(
        self,
        masked_pages: List[MaskedPage],
        target_language: str,
    ) -> TranslationResult:
        if not self.is_configured():
            raise TranslationNotConfiguredError("Translation provider not configured")
        provider = self.active_provider()
        if provider is self.sarvam:
            try:
                return self.sarvam.translate_pages(masked_pages, target_language)
            except TranslationServiceError:
                if self.fallback.is_configured():
                    return self.fallback.translate_pages(masked_pages, target_language)
                raise
        return provider.translate_pages(masked_pages, target_language)
