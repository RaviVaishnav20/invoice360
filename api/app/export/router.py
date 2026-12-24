"""The export API (S-33.4).

    GET /export.xlsx   the user's data as an Excel workbook, one sheet each
    GET /export.zip    the same sheets as CSV files in a ZIP

During an admin's "view as" both export the viewed user's spending only, read from the admin
spending views (`app.export.sheets.build`), and each export is written to the audit log
(`export.spending`).
"""

from collections.abc import Callable, Sequence
from typing import Any

from fastapi import APIRouter, Response

from app.admin.view_as import view_as_allowed
from app.audit import record
from app.auth.deps import CurrentUser, Spending, UserDB
from app.export import files
from app.export.sheets import Scope, Sheet, build
from app.models import AuditAction, User
from app.overview import service as overview

router = APIRouter(tags=["export"], responses={401: {}})


def _export(
    scope: Spending,
    db: UserDB,
    user: CurrentUser,
    kind: str,
    write: Callable[[Sequence[Sheet]], bytes],
    media_type: str,
) -> Response:
    with scope.reading(db):
        sheets = build(db, Scope(scope.user_id, scope.display_currency, scope.source))
    spending_only = scope.source.views
    if spending_only:
        record(db, user, AuditAction.EXPORT_SPENDING, db.get(User, scope.user_id), {"format": kind})
        db.commit()
    stem = "invoice360-spending" if spending_only else "invoice360-export"
    name = f"{stem}-{overview.today().isoformat()}.{kind}"
    return Response(
        write(sheets),
        media_type=media_type,
        headers={
            "content-disposition": f'attachment; filename="{name}"',
            "cache-control": "no-store",
        },
    )


_XLSX: dict[int | str, dict[str, Any]] = {200: {"content": {files.XLSX_MEDIA_TYPE: {}}}}
_ZIP: dict[int | str, dict[str, Any]] = {200: {"content": {files.ZIP_MEDIA_TYPE: {}}}}


@router.get("/export.xlsx", response_class=Response, responses=_XLSX)
@view_as_allowed
def export_xlsx(scope: Spending, db: UserDB, user: CurrentUser) -> Response:
    return _export(scope, db, user, "xlsx", files.to_xlsx, files.XLSX_MEDIA_TYPE)


@router.get("/export.zip", response_class=Response, responses=_ZIP)
@view_as_allowed
def export_zip(scope: Spending, db: UserDB, user: CurrentUser) -> Response:
    return _export(scope, db, user, "zip", files.to_zip, files.ZIP_MEDIA_TYPE)
