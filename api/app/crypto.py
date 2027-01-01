"""Symmetric encryption for secrets stored in the database (refresh tokens, statement passwords).

Fernet (AES-128-CBC + HMAC-SHA256) with `APP_ENCRYPTION_KEY`. Run `python -m app.crypto` (or
`make gen-key`) to print a new key.
"""

from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings


class DecryptionError(Exception):
    """The token is corrupt or was encrypted with a different key."""


def generate_key() -> str:
    return Fernet.generate_key().decode("ascii")


def _fernet(key: str | None) -> Fernet:
    if key is None:
        key = get_settings().secret("app_encryption_key").get_secret_value()
    return Fernet(key)


def encrypt(plaintext: str, *, key: str | None = None) -> str:
    """Encrypt text and return a URL-safe token. Uses `APP_ENCRYPTION_KEY` unless `key` is given."""
    return _fernet(key).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(token: str, *, key: str | None = None) -> str:
    """Decrypt a token from `encrypt`. Raises `DecryptionError` if it is corrupt or the key is
    wrong."""
    try:
        return _fernet(key).decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeEncodeError):
        raise DecryptionError("could not decrypt: wrong key or corrupt token") from None


if __name__ == "__main__":
    print(generate_key())
