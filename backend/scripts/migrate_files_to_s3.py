"""Copy the uploaded files on this server's disk into the S3 bucket, under the keys the app reads
them by (app/core/storage.key_for: storage/invoices/12/<sha>.pdf -> invoices/12/<sha>.pdf).

Optional: with STORAGE_BACKEND=s3 the app still reads files that aren't in the bucket from the disk,
so files uploaded before the switch keep working without this. (While app/core/storage.S3_ENABLED
is False the app keeps every file on local disk, and this script refuses to run.)

Run from backend/ on the server that has the files, with the app's settings (S3_BUCKET, S3_REGION
and credentials or an IAM role). It works while STORAGE_BACKEND is still local: copy first, then
switch. Running it again is safe; it skips what's already copied.

    python scripts/migrate_files_to_s3.py                 # dry run (the default): reports, copies nothing
    python scripts/migrate_files_to_s3.py --apply         # copies, then checks each copy by its sha256
    python scripts/migrate_files_to_s3.py --apply --report copied.csv

What it does:
- every file under the storage folders (invoices, tickets, supporting documents, booking-
  conversation files, pending tickets, ID proofs, relocation evidence, boarding passes) is
  compared with the bucket by sha256: already there and the same, copied (--apply), or different
  in the bucket (reported and left alone unless --overwrite);
- each copy is downloaded again and its sha256 compared with the local file's;
- every file the database points to is checked to be on disk or in the bucket (read-only queries;
  --no-db to skip), so missing files show up before the switch, not after.

It never deletes or changes a local file and never writes to the database. Exit code 1 when
anything failed, differed or is missing.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from botocore.exceptions import ClientError  # noqa: E402

from app.core import storage  # noqa: E402
from app.core.config import settings  # noqa: E402

# Outcomes, per file.
SAME = "already in the bucket"
WOULD_COPY = "would copy"
COPIED = "copied and verified"
DIFFERENT = "DIFFERENT in the bucket (left alone)"
WOULD_OVERWRITE = "would overwrite (different in the bucket)"
OVERWRITTEN = "overwritten and verified"
FAILED = "FAILED"
PROBLEMS = {DIFFERENT, FAILED}


@dataclass
class Result:
    path: str
    key: str
    size: int
    outcome: str
    detail: str = ""


@dataclass
class Summary:
    results: list[Result] = field(default_factory=list)
    missing_from_db: list[tuple[str, str]] = field(default_factory=list)  # (what, path)

    def count(self, outcome: str) -> int:
        return sum(1 for r in self.results if r.outcome == outcome)

    @property
    def ok(self) -> bool:
        return not any(r.outcome in PROBLEMS for r in self.results) and not self.missing_from_db


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def local_files() -> list[Path]:
    """Every file under the storage folders, in a stable order."""
    seen: set[str] = set()
    files = []
    for name in storage.ROOT_SETTINGS:
        root = Path(getattr(settings, name))
        if not root.is_dir():
            continue
        for folder, _dirs, names in os.walk(root):
            for filename in sorted(names):
                path = Path(folder) / filename
                marker = os.path.normcase(os.path.abspath(path))
                if marker not in seen:
                    seen.add(marker)
                    files.append(path)
    return sorted(files, key=lambda p: str(p))


def _remote_sha(client, bucket: str, key: str) -> str | None:
    """The object's sha256 (from its metadata, else by downloading it), or None if there's none."""
    try:
        head = client.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if str(error.response.get("Error", {}).get("Code")) in storage._MISSING:
            return None
        raise
    stored = (head.get("Metadata") or {}).get("sha256")
    if stored:
        return stored
    return sha256(client.get_object(Bucket=bucket, Key=key)["Body"].read())


def _copy_and_verify(client, bucket: str, key: str, data: bytes, path: Path) -> str | None:
    """Uploads, downloads it again and compares; returns a problem, or None when it matches."""
    digest = sha256(data)
    client.put_object(
        Bucket=bucket,
        Key=key,
        Body=data,
        ContentType=storage.content_type_for(path),
        Metadata={"sha256": digest},
    )
    copied = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    if sha256(copied) != digest:
        return f"the copy's sha256 {sha256(copied)} isn't the file's {digest}"
    return None


def migrate_one(client, bucket: str, path: Path, *, apply: bool, overwrite: bool) -> Result:
    key = ""
    try:
        key = storage.key_for(path)
        data = path.read_bytes()
        digest = sha256(data)
        remote = _remote_sha(client, bucket, key)
        if remote == digest:
            return Result(str(path), key, len(data), SAME)
        if remote is not None and not overwrite:
            return Result(str(path), key, len(data), DIFFERENT, f"bucket sha256 {remote}, file {digest}")
        if not apply:
            return Result(str(path), key, len(data), WOULD_COPY if remote is None else WOULD_OVERWRITE)
        problem = _copy_and_verify(client, bucket, key, data, path)
        if problem:
            return Result(str(path), key, len(data), FAILED, problem)
        return Result(str(path), key, len(data), COPIED if remote is None else OVERWRITTEN)
    except Exception as error:  # noqa: BLE001 — reported per file; the others still run
        return Result(str(path), key, path.stat().st_size if path.exists() else 0, FAILED, repr(error))


async def _db_paths() -> list[tuple[str, str]]:
    """(what, stored path) for every file the database points to. Read-only."""
    from sqlalchemy import text

    from app.core.database import AsyncSessionLocal
    from app.services.travel_id_proof_service import id_proof_path

    queries = {
        "invoice": "SELECT storage_path FROM invoices WHERE storage_path IS NOT NULL",
        "ticket": "SELECT storage_path FROM travel_request_tickets WHERE storage_path IS NOT NULL",
        "supporting document": (
            "SELECT storage_path FROM travel_request_supporting_documents WHERE storage_path IS NOT NULL"
        ),
        "conversation file": "SELECT storage_path FROM travel_agent_message_files WHERE storage_path IS NOT NULL",
        "relocation evidence": (
            "SELECT evidence_path FROM relocation_requests WHERE evidence_path IS NOT NULL AND evidence_path <> ''"
        ),
        "boarding pass": (
            "SELECT boarding_pass_path FROM travel_trips "
            "WHERE boarding_pass_path IS NOT NULL AND boarding_pass_path <> ''"
        ),
    }
    out: list[tuple[str, str]] = []
    async with AsyncSessionLocal() as db:
        for what, sql in queries.items():
            out += [(what, row[0]) for row in (await db.execute(text(sql))).all()]
        for what, sql in (
            ("profile ID", "SELECT id, id_proof_ref FROM users WHERE id_proof_ref IS NOT NULL AND id_proof_ref <> ''"),
            (
                "request ID",
                "SELECT employee_user_id, id_proof_ref FROM travel_requests "
                "WHERE id_proof_ref IS NOT NULL AND id_proof_ref <> ''",
            ),
        ):
            for user_id, ref in (await db.execute(text(sql))).all():
                path = id_proof_path(user_id, ref)
                if path is not None:
                    out.append((what, str(path)))
    return out


def check_db(client, bucket: str, local_keys: set[str]) -> list[tuple[str, str]]:
    """What the database points to that's neither on disk nor in the bucket."""
    from app.core.database import engine

    async def gather():
        try:
            return await _db_paths()
        finally:
            await engine.dispose()

    missing = []
    for what, stored in sorted(set(asyncio.run(gather()))):
        key = storage.key_for(stored)
        if key in local_keys:
            continue
        try:
            client.head_object(Bucket=bucket, Key=key)
        except ClientError as error:
            if str(error.response.get("Error", {}).get("Code")) in storage._MISSING:
                missing.append((what, stored))
                continue
            raise
    return missing


def run(argv: list[str] | None = None) -> Summary:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--apply", action="store_true", help="copy the files (without it: a dry run)")
    parser.add_argument("--overwrite", action="store_true", help="replace objects that differ from the file")
    parser.add_argument("--bucket", default=None, help="the bucket (default: S3_BUCKET)")
    parser.add_argument("--workers", type=int, default=4, help="files copied at once (default 4)")
    parser.add_argument("--no-db", action="store_true", help="skip checking the files the database points to")
    parser.add_argument("--report", default=None, help="write every file's outcome to this CSV")
    parser.add_argument("--quiet", action="store_true", help="only the problems and the totals")
    args = parser.parse_args(argv)
    if not storage.S3_ENABLED:
        raise SystemExit(
            "S3 storage is switched off (app/core/storage.S3_ENABLED = False), so there's nothing to "
            "migrate. Nothing was copied."
        )

    bucket = (args.bucket or settings.s3_bucket or "").strip()
    if not bucket:
        parser.error("set S3_BUCKET (or pass --bucket)")
    client = storage.S3Storage(
        bucket, settings.s3_region, settings.s3_access_key_id, settings.s3_secret_access_key
    ).client
    client.head_bucket(Bucket=bucket)  # fails early on a wrong bucket or missing access

    files = local_files()
    mode = "APPLY" if args.apply else "DRY RUN (nothing is copied; add --apply)"
    print(f"{mode}: {len(files)} files under the storage folders -> s3://{bucket}")
    summary = Summary()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        summary.results = list(
            pool.map(lambda p: migrate_one(client, bucket, p, apply=args.apply, overwrite=args.overwrite), files)
        )
    for r in summary.results:
        if r.outcome in PROBLEMS or (not args.quiet and r.outcome != SAME):
            print(f"  {r.outcome:<42} {r.key}  ({r.size:,} bytes){'  ' + r.detail if r.detail else ''}")

    if not args.no_db:
        local_keys = {r.key for r in summary.results}
        summary.missing_from_db = check_db(client, bucket, local_keys)
        for what, stored in summary.missing_from_db:
            print(f"  MISSING ({what}): the database points to {stored}, which is neither on disk nor in the bucket")

    if args.report:
        with open(args.report, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["path", "key", "bytes", "outcome", "detail"])
            for r in summary.results:
                writer.writerow([r.path, r.key, r.size, r.outcome, r.detail])
            for what, stored in summary.missing_from_db:
                writer.writerow([stored, storage.key_for(stored), "", f"MISSING ({what})", ""])

    totals = {o: summary.count(o) for o in (SAME, WOULD_COPY, COPIED, WOULD_OVERWRITE, OVERWRITTEN, DIFFERENT, FAILED)}
    parts = [f"{n} {o}" for o, n in totals.items() if n]
    if summary.missing_from_db:
        parts.append(f"{len(summary.missing_from_db)} missing (database)")
    print("Totals: " + (", ".join(parts) or "no files found"))
    print("No local file was changed or deleted.")
    return summary


if __name__ == "__main__":
    sys.exit(0 if run().ok else 1)
