"""POST /share: the Android share target (S-16.4, architecture §7).

The installed app's manifest names `/share` as its share target, so sharing a PDF or screenshot
from another app posts it here as multipart (`files`) in a top-level navigation. The files become
documents in a new batch, and the browser is sent on (303) to the Upload tab, which says how many
were added. The answer is always a redirect, never JSON, because the user sees it as a page:

- signed out: to sign-in, then the Upload tab (the shared files are lost; share again)
- view-as or another refusal: to the Upload tab with `shared=failed`
"""

from typing import Annotated
from urllib.parse import urlencode

import redis
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi import status as http
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.auth.deps import get_current_user, get_session_store, get_view_as_store
from app.db import get_db
from app.documents.router import StorageDep
from app.documents.service import IncomingFile, UploadError, upload_documents
from app.models import SourceChannel
from app.ratelimit import check_user, upload_limit
from app.redis_client import get_redis

router = APIRouter(tags=["documents"])

UPLOAD_PAGE = "/upload"
SIGN_IN = "/sign-in?" + urlencode({"next": UPLOAD_PAGE})


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=http.HTTP_303_SEE_OTHER)


def _upload_page(**params: object) -> RedirectResponse:
    return _go(f"{UPLOAD_PAGE}?{urlencode(params)}")


@router.post("/share", response_class=RedirectResponse, status_code=http.HTTP_303_SEE_OTHER)
def share(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    storage: StorageDep,
    client: Annotated[redis.Redis, Depends(get_redis)],
    files: Annotated[list[UploadFile], File()] = [],  # noqa: B006 - FastAPI copies defaults
) -> RedirectResponse:
    try:
        user = get_current_user(request, db, get_session_store(client), get_view_as_store(client))
    except HTTPException as exc:
        if exc.status_code == http.HTTP_401_UNAUTHORIZED:
            return _go(SIGN_IN)
        return _upload_page(shared="failed")
    try:
        check_user(client, "upload", user.id, upload_limit())
    except HTTPException:
        return _upload_page(shared="failed")
    try:
        incoming = [IncomingFile(f.filename or "", f.file) for f in files]
        result = upload_documents(db, storage, user.id, incoming, channel=SourceChannel.SHARE)
    except UploadError:
        return _upload_page(shared="failed")
    stored = len({r.document_id for r in result.results if r.document_id is not None})
    rejected = sum(1 for r in result.results if r.status == "rejected")
    return _upload_page(shared=stored, rejected=rejected)
