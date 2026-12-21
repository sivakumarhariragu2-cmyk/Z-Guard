from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.database.session import get_db
from app.schemas.document import (
    ShareAccessRequest,
    ShareLinkCreateOut,
    ShareLinkCreateRequest,
    ShareLinkOut,
    SharePublicInfoOut,
)
from app.services.sharing_service import (
    ShareAccessError,
    access_shared_document_service,
    create_share_link_service,
    get_public_share_info_service,
    list_share_links_service,
    revoke_share_link_service,
)

router = APIRouter(prefix="/shares", tags=["shares"])


@router.post("", response_model=ShareLinkCreateOut, status_code=status.HTTP_201_CREATED)
def create_share_link(
    body: ShareLinkCreateRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ShareLinkCreateOut:
    try:
        return create_share_link_service(db, settings, body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ShareAccessError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("", response_model=list[ShareLinkOut])
def list_share_links(
    document_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> list[ShareLinkOut]:
    return list_share_links_service(db, document_id=document_id)


@router.post("/{share_id}/revoke", response_model=ShareLinkOut)
def revoke_share_link(
    share_id: str,
    db: Session = Depends(get_db),
) -> ShareLinkOut:
    try:
        return revoke_share_link_service(db, share_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/access/{token}", response_model=SharePublicInfoOut)
def get_public_share_info(
    token: str,
    db: Session = Depends(get_db),
) -> SharePublicInfoOut:
    try:
        return get_public_share_info_service(db, token)
    except ShareAccessError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.post("/access/{token}")
def download_shared_document(
    token: str,
    request: Request,
    body: ShareAccessRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    forwarded_for = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    client_ip = forwarded_for or (request.client.host if request.client else "unknown")
    try:
        path, filename, media_type = access_shared_document_service(
            db,
            settings,
            token,
            password=body.password if body else None,
            client_ip=client_ip,
        )
    except ShareAccessError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.detail,
            headers=exc.headers or None,
        ) from exc

    return FileResponse(
        path=str(path),
        filename=filename,
        media_type=media_type,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "X-Content-Type-Options": "nosniff",
        },
    )
