"""File storage behind one small interface (S-3.1, architecture §3, §4.1).

Keys are relative POSIX paths. Documents use `{user_id}/{document_id}/original.{ext}` for the file
as uploaded and `{user_id}/{document_id}/pages/{NNN}.{ext}` for page images. `LocalStorage` keeps
them under `STORAGE_PATH` (a Docker volume). Another backend (Azure Blob) can replace it later by
implementing `Storage`.

Storage holds no access rules: callers check that the user may read a document before they open
its files.
"""

import hashlib
import os
import re
import shutil
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import BinaryIO, Protocol

from app.config import get_settings

CHUNK_SIZE = 1024 * 1024
_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class StorageError(RuntimeError):
    """A key is invalid or a file is missing."""


class FileTooLarge(StorageError):
    """The stream was longer than the size limit; nothing was kept."""


@dataclass(frozen=True)
class StoredFile:
    key: str
    size: int
    sha256: str


class Storage(Protocol):
    def save(self, key: str, stream: BinaryIO, max_bytes: int | None = None) -> StoredFile:
        """Write `stream` to `key` (replacing it), computing its size and SHA-256 on the way.
        Raises `FileTooLarge` past `max_bytes`, leaving nothing behind."""
        ...

    def open(self, key: str) -> BinaryIO: ...

    def iter_chunks(self, key: str, chunk_size: int = CHUNK_SIZE) -> Iterator[bytes]: ...

    def exists(self, key: str) -> bool: ...

    def delete_prefix(self, prefix: str) -> None:
        """Delete every file under `prefix` (a folder key); a missing prefix is fine."""
        ...


def check_key(key: str) -> str:
    """`key` if it is a safe relative path: no absolute paths, `..`, empty or hidden segments."""
    parts = key.split("/")
    if not key or not all(_SEGMENT.match(part) for part in parts):
        raise StorageError("invalid storage key")
    if any(part in (".", "..") for part in parts):
        raise StorageError("invalid storage key")
    return key


class LocalStorage:
    """Files on the local filesystem under `root`. Writes are atomic (temp file + rename)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str) -> Path:
        path = self.root / check_key(key)
        # Defence in depth: never leave the root, even through a symlink.
        if not path.resolve().is_relative_to(self.root.resolve()):
            raise StorageError("invalid storage key")
        return path

    def save(self, key: str, stream: BinaryIO, max_bytes: int | None = None) -> StoredFile:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        size = 0
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".upload-")
        try:
            with os.fdopen(fd, "wb") as out:
                while chunk := stream.read(CHUNK_SIZE):
                    size += len(chunk)
                    if max_bytes is not None and size > max_bytes:
                        raise FileTooLarge(f"file is larger than {max_bytes} bytes")
                    digest.update(chunk)
                    out.write(chunk)
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return StoredFile(key=key, size=size, sha256=digest.hexdigest())

    def open(self, key: str) -> BinaryIO:
        try:
            return self._path(key).open("rb")
        except FileNotFoundError:
            raise StorageError("file not found") from None

    def iter_chunks(self, key: str, chunk_size: int = CHUNK_SIZE) -> Iterator[bytes]:
        with self.open(key) as handle:
            while chunk := handle.read(chunk_size):
                yield chunk

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete_prefix(self, prefix: str) -> None:
        path = self._path(prefix.rstrip("/"))
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()


@lru_cache
def get_storage() -> Storage:
    """The app's storage. FastAPI dependency; tests override it or point STORAGE_PATH elsewhere."""
    return LocalStorage(get_settings().storage_path)
