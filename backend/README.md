# Z-Guard Backend (FastAPI Integration Target)

This directory is reserved for the future FastAPI backend service.

Planned API modules mapped to `frontend/src/services/api.ts`:
- `POST /api/v1/documents/upload` — Document ingestion & SHA-256 deduplication
- `POST /api/v1/documents/{id}/extract` — Text extraction & OCR
- `POST /api/v1/documents/{id}/scan` — PII & sensitive data detection
- `POST /api/v1/documents/{id}/review` — Human-in-the-loop approval/rejection/editing
- `POST /api/v1/documents/{id}/translate` — Translation & summarization
- `POST /api/v1/documents/{id}/redact` — Permanent redaction & protected export
- `POST /api/v1/documents/{id}/verify` — Redaction integrity & residual scan verification
- `GET  /api/v1/reports` & `/api/v1/audit` — Compliance reports & audit logs
