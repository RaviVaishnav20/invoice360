"""Where a document imported from Gmail came from (S-32.1, S-34.2): the email's sender, subject and
date (`documents.source_email`), and the Gmail account it was imported through. Never the email's
body. Only the owner sees it; admin "view as" never does (§13), which the documents and batches
routes enforce by not being `@view_as_allowed`.
"""

import datetime as dt
import uuid
from collections.abc import Iterable

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ConnectedAccount


class SourceEmail(BaseModel):
    from_name: str | None = None
    from_email: str | None = None
    subject: str | None = None
    sent_at: dt.datetime | None = None


def gmail_accounts(
    db: Session, user_id: uuid.UUID, ids: Iterable[uuid.UUID | None]
) -> dict[uuid.UUID, str]:
    """The email address of each of the user's connected accounts in `ids`."""
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    rows = db.execute(
        select(ConnectedAccount.id, ConnectedAccount.email).where(
            ConnectedAccount.user_id == user_id, ConnectedAccount.id.in_(wanted)
        )
    ).all()
    return {account_id: email for account_id, email in rows}
