FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    ZGUARD_DATABASE_URL="sqlite:////data/zguard.db" \
    ZGUARD_STORAGE_DIR="/data/storage" \
    ZGUARD_MODEL_CACHE_DIR="/data/models" \
    HF_HOME="/data/models/huggingface"

WORKDIR /app

# Install Linux runtime deps: Noto Tamil/Latin fonts for translated PDFs, Tesseract OCR, and OpenCV/ONNX runtime libs
RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-noto-core \
    fonts-noto-extra \
    fonts-dejavu-core \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-tam \
    libglib2.0-0 \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Install CPU-only PyTorch first to avoid pulling multi-GB CUDA wheels
COPY requirements.txt ./
RUN pip install --upgrade pip && \
    pip install --index-url https://download.pytorch.org/whl/cpu "torch>=2.2.0" && \
    pip install --extra-index-url https://download.pytorch.org/whl/cpu -r requirements.txt

# Optional build-time preload (disabled by default so Docker builds stay lightweight and never fail on EasyOCR downloads)
ARG PRELOAD_EASYOCR_TAMIL=0
RUN if [ "$PRELOAD_EASYOCR_TAMIL" = "1" ]; then \
      mkdir -p /opt/zguard-models/easyocr && \
      python -c "import easyocr; easyocr.Reader(['ta'], gpu=False, model_storage_directory='/opt/zguard-models/easyocr', download_enabled=True, verbose=False)"; \
    fi

# Smoke-check RapidOCR bundled ONNX engine
RUN python -c "from rapidocr_onnxruntime import RapidOCR; RapidOCR()"

# Copy only application code (never .env, *.db, storage, or local caches)
COPY app ./app

RUN mkdir -p /data/storage /data/models

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}/api/v1/health', timeout=5)"

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1"]
