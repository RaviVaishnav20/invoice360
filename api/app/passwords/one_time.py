"""A password the user typed for one document without saving it (S-24.3, architecture §9.2).

The API checks it, then hands it to the worker here: encrypted with the app key, kept in Redis for
`ONE_TIME_TTL_SECONDS`, and deleted when the worker reads it. If the worker gets to the document
after that, the document simply asks for the password again.
"""

import logging
import uuid

from app.crypto import DecryptionError, decrypt, encrypt
from app.redis_client import get_redis

log = logging.getLogger(__name__)

ONE_TIME_TTL_SECONDS = 3600


def one_time_key(user_id: uuid.UUID, document_id: uuid.UUID) -> str:
    return f"document_password:{user_id}:{document_id}"


def give(user_id: uuid.UUID, document_id: uuid.UUID, password: str) -> None:
    """Keep `password`, encrypted, for the worker's next try at the document."""
    get_redis().set(one_time_key(user_id, document_id), encrypt(password), ex=ONE_TIME_TTL_SECONDS)


def take(user_id: uuid.UUID, document_id: uuid.UUID) -> str | None:
    """The password given for the document, once; None when there is none (never given, already
    taken or expired)."""
    token = get_redis().getdel(one_time_key(user_id, document_id))
    if not isinstance(token, str):
        return None
    try:
        return decrypt(token)
    except DecryptionError:  # given under another APP_ENCRYPTION_KEY
        log.warning("unlock: the password given for document %s can't be decrypted", document_id)
        return None
