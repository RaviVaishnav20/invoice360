"""Fernet encryption helper."""

import pytest

from app.crypto import DecryptionError, decrypt, encrypt, generate_key

PLAINTEXT = "s3cret pässword ✓"


def test_round_trip_with_settings_key() -> None:
    token = encrypt(PLAINTEXT)
    assert PLAINTEXT not in token
    assert decrypt(token) == PLAINTEXT


def test_round_trip_with_explicit_key() -> None:
    key = generate_key()
    assert decrypt(encrypt("refresh-token", key=key), key=key) == "refresh-token"


def test_same_text_encrypts_differently() -> None:
    assert encrypt("same") != encrypt("same")


def test_wrong_key_fails() -> None:
    token = encrypt("hello", key=generate_key())
    with pytest.raises(DecryptionError):
        decrypt(token, key=generate_key())


def test_corrupt_token_fails() -> None:
    token = encrypt("hello")
    with pytest.raises(DecryptionError):
        decrypt(token[:-4] + "AAAA")
    with pytest.raises(DecryptionError):
        decrypt("not a token")
