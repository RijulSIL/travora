"""Where uploaded files live: bills, tickets, ID proofs, relocation evidence, supporting documents,
files sent in the booking conversations and boarding passes.

SWITCHED OFF FOR NOW (2026-12-03): S3_ENABLED below is False, so every file is kept on this
server's disk in the *_storage_dir folders, as always — whatever STORAGE_BACKEND or the S3_*
settings say. The S3 code below is kept, unused, for when it's wanted; to bring it back, set
S3_ENABLED = True and then STORAGE_BACKEND=s3 (scripts/migrate_files_to_s3.py copies the files).

With it on: STORAGE_BACKEND=local (the default) keeps them on disk; STORAGE_BACKEND=s3 keeps them in
the private bucket S3_BUCKET.

Callers keep using the path they always have — storage/invoices/12/<sha256>.pdf — and the database
keeps storing it unchanged. The S3 key is that path below the storage folders,
invoices/12/<sha256>.pdf (key_for). With S3:

- reads and existence checks look in the bucket first, then on local disk, so files uploaded before
  the switch keep working until scripts/migrate_files_to_s3.py has copied them;
- new files go to the bucket only (with their sha256 in the object's metadata, for verifying);
- a delete removes the file from both, so a deleted file can't come back from the disk copy.

boto3 blocks, so every call runs in a worker thread (asyncio.to_thread), never on the event loop.
Disk calls do too, so both backends behave the same.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import os
import threading
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from fastapi.responses import Response

from app.core.config import settings

logger = logging.getLogger(__name__)

# Keeping uploads in S3 is switched off (2026-12-03): False keeps every file on local disk, whatever
# the settings say. Don't turn it on unless asked to.
S3_ENABLED = False

# The storage folders. A key starts with the folder's own name: storage/invoices/… -> invoices/…
ROOT_SETTINGS = (
    "invoice_storage_dir",
    "travel_ticket_storage_dir",
    "relocation_evidence_storage_dir",
    "travel_id_proof_storage_dir",
    "boarding_pass_storage_dir",
)
# S3 error codes that mean "no such object" (a 403 instead means the IAM policy lacks s3:ListBucket).
_MISSING = {"404", "NoSuchKey", "NotFound"}


# ------------------------------------------------------------------ keys


def _slashes(value: str) -> str:
    return value.replace("\\", "/")


def _same(value: str) -> str:
    """For comparing paths: Windows paths ignore case."""
    return value.lower() if os.name == "nt" else value


def _below(path: str, root: str) -> str | None:
    """What follows `root` in `path` ("12/x.pdf"), or None when it isn't below it."""
    root = root.rstrip("/")
    if root and _same(path).startswith(_same(root) + "/"):
        return path[len(root) + 1 :]
    return None


def key_for(path: str | os.PathLike) -> str:
    """The S3 key of a stored file: where it is below the storage folders, with forward slashes.

    storage/invoices/12/<sha>.pdf, storage\\invoices\\12\\<sha>.pdf (written on Windows) and
    /app/storage/invoices/12/<sha>.pdf all give invoices/12/<sha>.pdf."""
    raw = _slashes(os.fspath(path)).strip()
    if not raw:
        raise ValueError("No file path given")
    absolute = _slashes(os.path.abspath(raw))
    rest = None
    for name in ROOT_SETTINGS:
        root = _slashes(str(getattr(settings, name))).strip()
        for candidate, base in ((raw, root), (absolute, _slashes(os.path.abspath(root)))):
            below = _below(candidate, base)
            if below is not None:
                if not below.strip("/"):
                    raise ValueError(f"Not a file: {path}")  # the folder itself
                rest = f"{root.rstrip('/').rsplit('/', 1)[-1]}/{below}"
                break
        if rest is not None:
            break
    if rest is None:
        # Kept under a folder the settings no longer name: what follows its "storage" folder.
        parts = raw.split("/")
        lowered = [_same(p) for p in parts]
        if "storage" in lowered:
            rest = "/".join(parts[lowered.index("storage") + 1 :])
        else:
            rest = raw.split(":", 1)[-1] if len(raw) > 1 and raw[1] == ":" else raw  # no drive letter
            logger.warning("File %s isn't under a storage folder; keeping it as %s", path, rest.lstrip("/"))
    parts = [p for p in rest.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError(f"Not a storable file path: {path}")
    return "/".join(parts)


def content_type_for(path: str | os.PathLike) -> str:
    suffix = Path(os.fspath(path)).suffix.lower()
    return {".heic": "image/heic", ".heif": "image/heif"}.get(suffix) or (
        mimetypes.guess_type(f"x{suffix}")[0] or "application/octet-stream"
    )


# ------------------------------------------------------------------ backends


class LocalStorage:
    """Files on this server's disk, at their path."""

    name = "local"

    def save(self, path, data: bytes, content_type: str | None = None) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def read(self, path) -> bytes | None:
        try:
            return Path(path).read_bytes()
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            return None

    def exists(self, path) -> bool:
        return Path(path).is_file()

    def delete(self, path) -> None:
        try:
            Path(path).unlink()
        except FileNotFoundError:
            pass


LOCAL = LocalStorage()


class S3Storage:
    """Files in a private S3 bucket, keyed by key_for(path); local disk is still read for files
    not in the bucket. The client is made on first use, in the worker thread."""

    name = "s3"

    def __init__(self, bucket: str, region: str | None, access_key_id: str | None, secret_access_key: str | None):
        self.bucket = bucket
        self._region = region
        self._keys = (access_key_id, secret_access_key)
        self._client = None
        self._lock = threading.Lock()

    @property
    def client(self):
        if self._client is None:
            with self._lock:
                if self._client is None:
                    import boto3
                    from botocore.config import Config

                    access_key_id, secret_access_key = self._keys
                    self._client = boto3.client(
                        "s3",
                        region_name=self._region or None,
                        # None: boto3's own credentials (the server's IAM role) — preferred.
                        aws_access_key_id=access_key_id or None,
                        aws_secret_access_key=secret_access_key or None,
                        config=Config(
                            retries={"max_attempts": 4, "mode": "standard"}, connect_timeout=5, read_timeout=30
                        ),
                    )
        return self._client

    @staticmethod
    def _missing(error) -> bool:
        return str(getattr(error, "response", {}).get("Error", {}).get("Code")) in _MISSING

    def save(self, path, data: bytes, content_type: str | None = None) -> None:
        self.client.put_object(
            Bucket=self.bucket,
            Key=key_for(path),
            Body=data,
            ContentType=content_type or content_type_for(path),
            Metadata={"sha256": hashlib.sha256(data).hexdigest()},
        )

    def read(self, path) -> bytes | None:
        from botocore.exceptions import ClientError

        try:
            return self.client.get_object(Bucket=self.bucket, Key=key_for(path))["Body"].read()
        except ClientError as error:
            if self._missing(error):
                return LOCAL.read(path)  # uploaded before the switch to S3
            raise

    def exists(self, path) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=key_for(path))
            return True
        except ClientError as error:
            if self._missing(error):
                return LOCAL.exists(path)
            raise

    def delete(self, path) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key_for(path))
        LOCAL.delete(path)  # or it would still be read from disk


@lru_cache(maxsize=4)
def _s3(bucket: str, region: str | None, access_key_id: str | None, secret_access_key: str | None) -> S3Storage:
    return S3Storage(bucket, region, access_key_id, secret_access_key)


def backend() -> LocalStorage | S3Storage:
    """The storage in use now: always local disk while S3_ENABLED is off, whatever
    settings.storage_backend says."""
    if S3_ENABLED and settings.storage_backend == "s3" and settings.s3_bucket:
        return _s3(settings.s3_bucket, settings.s3_region, settings.s3_access_key_id, settings.s3_secret_access_key)
    return LOCAL


# ------------------------------------------------------------------ what callers use


async def save(path: str | os.PathLike, data: bytes, content_type: str | None = None) -> None:
    """Stores `data` as the file at `path`, replacing any file there."""
    await asyncio.to_thread(backend().save, path, data, content_type)


async def read(path: str | os.PathLike | None) -> bytes | None:
    """The file's bytes, or None when there's no such file."""
    if not path:
        return None
    return await asyncio.to_thread(backend().read, path)


async def exists(path: str | os.PathLike | None) -> bool:
    if not path:
        return False
    return await asyncio.to_thread(backend().exists, path)


async def delete(path: str | os.PathLike | None) -> None:
    """Removes the file; no error if it's already gone."""
    if path:
        await asyncio.to_thread(backend().delete, path)


def file_response(
    content: bytes, *, media_type: str | None, filename: str | None, inline: bool = False
) -> Response:
    """A file to download, with the Content-Disposition FastAPI's FileResponse gave it (so links
    open as before): attachment unless `inline`, the name RFC 5987-encoded when it needs it."""
    media_type = media_type or (content_type_for(filename) if filename else "application/octet-stream")
    headers = {}
    if filename:
        disposition = "inline" if inline else "attachment"
        quoted = quote(filename)
        headers["Content-Disposition"] = (
            f"{disposition}; filename*=utf-8''{quoted}"
            if quoted != filename
            else f'{disposition}; filename="{filename}"'
        )
    return Response(content=content, media_type=media_type, headers=headers)
