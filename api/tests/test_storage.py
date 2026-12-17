"""LocalStorage: atomic writes, hashing, size limit and safe keys (S-3.1)."""

import hashlib
import io
from pathlib import Path

import pytest

from app.storage import FileTooLarge, LocalStorage, StorageError, check_key


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(tmp_path)


def test_save_and_read_back(storage: LocalStorage, tmp_path: Path) -> None:
    data = b"hello invoice" * 100_000  # more than one chunk
    stored = storage.save("u/d/original.jpg", io.BytesIO(data))
    assert stored.size == len(data)
    assert stored.sha256 == hashlib.sha256(data).hexdigest()
    assert storage.exists("u/d/original.jpg")
    assert b"".join(storage.iter_chunks("u/d/original.jpg")) == data
    assert (tmp_path / "u" / "d" / "original.jpg").read_bytes() == data
    assert [p.name for p in (tmp_path / "u" / "d").iterdir()] == ["original.jpg"]  # no temp file


def test_too_large_leaves_nothing(storage: LocalStorage, tmp_path: Path) -> None:
    with pytest.raises(FileTooLarge):
        storage.save("u/d/original.jpg", io.BytesIO(b"x" * 11), max_bytes=10)
    assert not storage.exists("u/d/original.jpg")
    assert list((tmp_path / "u" / "d").iterdir()) == []


def test_exactly_the_limit_is_fine(storage: LocalStorage) -> None:
    assert storage.save("u/d/a.png", io.BytesIO(b"x" * 10), max_bytes=10).size == 10


def test_delete_prefix(storage: LocalStorage) -> None:
    storage.save("u/d/original.jpg", io.BytesIO(b"1"))
    storage.save("u/d/pages/001.jpg", io.BytesIO(b"2"))
    storage.save("u/other/original.jpg", io.BytesIO(b"3"))
    storage.delete_prefix("u/d")
    assert not storage.exists("u/d/original.jpg")
    assert not storage.exists("u/d/pages/001.jpg")
    assert storage.exists("u/other/original.jpg")
    storage.delete_prefix("u/missing")  # no error


def test_missing_file(storage: LocalStorage) -> None:
    with pytest.raises(StorageError):
        storage.open("u/d/nothing.jpg")


@pytest.mark.parametrize(
    "key", ["", "/etc/passwd", "../x", "u/../../x", "u//x", "u/./x", ".hidden", "u/x y", "u\\x"]
)
def test_unsafe_keys_are_refused(storage: LocalStorage, key: str) -> None:
    with pytest.raises(StorageError):
        check_key(key)
    with pytest.raises(StorageError):
        storage.save(key, io.BytesIO(b"x"))


def test_symlink_out_of_root_is_refused(storage: LocalStorage, tmp_path: Path) -> None:
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (tmp_path / "link").symlink_to(outside)
    with pytest.raises(StorageError):
        storage.save("link/file.jpg", io.BytesIO(b"x"))
