"""Cloud backup storage adapter supporting AWS S3 (Boto3) and local S3 mirror mode."""

from __future__ import annotations

import hashlib
import json
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from backend.notification import get_logger
from config.settings import get_settings, redact_secrets

logger = get_logger("backup_system.cloud")


@dataclass
class CloudUploadResult:
    """Outcome of a cloud upload and post-upload verification."""

    success: bool
    provider: str
    bucket: str
    key: str
    etag: Optional[str] = None
    version_id: Optional[str] = None
    checksum_sha256: Optional[str] = None
    attempts: int = 1
    error: Optional[str] = None


class CloudStorageError(RuntimeError):
    """Raised when cloud upload/download fails after retries."""


class CloudStorageClient:
    """Manages off-site backup storage in Amazon S3 or a deterministic local S3 mirror."""

    def __init__(self, mode: str | None = None, simulate_failure: bool | None = None):
        self.settings = get_settings()
        self.mode = (mode or self.settings.cloud_storage_mode).lower()
        self.simulate_failure = (
            self.settings.simulate_s3_failure if simulate_failure is None else simulate_failure
        )
        self._s3_client = None

    @property
    def s3_client(self):
        if self._s3_client is None:
            # Uses IAM role / environment / AWS shared credentials chain — never hardcoded keys
            self._s3_client = boto3.client("s3", region_name=self.settings.aws_region)
        return self._s3_client

    def build_s3_key(self, category: str, filename: str) -> str:
        prefix = self.settings.s3_prefix.strip("/")
        return f"{prefix}/{category}/{filename}" if prefix else f"{category}/{filename}"

    def _mock_object_path(self, bucket: str, key: str) -> Path:
        safe_key = key.lstrip("/")
        return self.settings.local_s3_mock_root / bucket / safe_key

    def _mock_meta_path(self, bucket: str, key: str) -> Path:
        obj = self._mock_object_path(bucket, key)
        return obj.with_suffix(obj.suffix + ".s3meta.json")

    def upload_backup(
        self,
        local_file: Path,
        category: str,
        checksum_sha256: str,
        max_retries: int | None = None,
        retry_backoff_seconds: float = 0.5,
    ) -> CloudUploadResult:
        """Upload a backup file to S3 (or local mirror) with retry and post-upload verification."""
        if not local_file.exists():
            raise FileNotFoundError(f"Local backup file not found: {local_file}")

        bucket = self.settings.s3_bucket_name
        key = self.build_s3_key(category, local_file.name)
        retries = max(1, max_retries or self.settings.s3_max_retries)
        last_error: str | None = None

        for attempt in range(1, retries + 1):
            try:
                if self.simulate_failure:
                    raise CloudStorageError("Simulated S3 upload failure for resilience testing")

                if self.mode == "s3":
                    result = self._upload_to_aws_s3(local_file, bucket, key, checksum_sha256)
                else:
                    result = self._upload_to_local_mock(local_file, bucket, key, checksum_sha256)

                result.attempts = attempt
                logger.info(
                    "Cloud upload succeeded (%s) s3://%s/%s in %d attempt(s)",
                    self.mode,
                    bucket,
                    key,
                    attempt,
                )
                return result
            except (ClientError, BotoCoreError, CloudStorageError, OSError) as exc:
                last_error = redact_secrets(str(exc))
                logger.warning(
                    "Cloud upload attempt %d/%d failed for %s: %s",
                    attempt,
                    retries,
                    key,
                    last_error,
                )
                if attempt < retries:
                    time.sleep(retry_backoff_seconds * (2 ** (attempt - 1)))

        return CloudUploadResult(
            success=False,
            provider=self.mode,
            bucket=bucket,
            key=key,
            attempts=retries,
            error=last_error or "Unknown cloud upload error",
        )

    def _upload_to_aws_s3(
        self, local_file: Path, bucket: str, key: str, checksum_sha256: str
    ) -> CloudUploadResult:
        extra_args: dict[str, Any] = {
            "Metadata": {"sha256": checksum_sha256},
            "ServerSideEncryption": "aws:kms" if self.settings.aws_kms_key_id else "AES256",
        }
        if self.settings.aws_kms_key_id:
            extra_args["SSEKMSKeyId"] = self.settings.aws_kms_key_id

        self.s3_client.upload_file(str(local_file), bucket, key, ExtraArgs=extra_args)
        head = self.s3_client.head_object(Bucket=bucket, Key=key)
        remote_size = int(head.get("ContentLength", -1))
        local_size = local_file.stat().st_size
        if remote_size != local_size:
            raise CloudStorageError(
                f"S3 size mismatch after upload: local={local_size}, remote={remote_size}"
            )
        remote_sha = (head.get("Metadata") or {}).get("sha256")
        if remote_sha and remote_sha != checksum_sha256:
            raise CloudStorageError("S3 metadata SHA-256 mismatch after upload")

        return CloudUploadResult(
            success=True,
            provider="s3",
            bucket=bucket,
            key=key,
            etag=(head.get("ETag") or "").strip('"'),
            version_id=head.get("VersionId"),
            checksum_sha256=checksum_sha256,
        )

    def _upload_to_local_mock(
        self, local_file: Path, bucket: str, key: str, checksum_sha256: str
    ) -> CloudUploadResult:
        dest = self._mock_object_path(bucket, key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(local_file, dest)

        actual_sha = self._sha256(dest)
        if actual_sha != checksum_sha256:
            raise CloudStorageError("Local S3 mirror checksum mismatch after copy")

        etag = hashlib.md5(dest.read_bytes()).hexdigest()
        version_id = f"mock-v-{int(time.time() * 1000)}"
        meta = {
            "bucket": bucket,
            "key": key,
            "etag": etag,
            "version_id": version_id,
            "size_bytes": dest.stat().st_size,
            "sha256": actual_sha,
            "encryption": "aws:kms" if self.settings.aws_kms_key_id else "AES256",
        }
        self._mock_meta_path(bucket, key).write_text(json.dumps(meta, indent=2), encoding="utf-8")

        return CloudUploadResult(
            success=True,
            provider="local_mock",
            bucket=bucket,
            key=key,
            etag=etag,
            version_id=version_id,
            checksum_sha256=actual_sha,
        )

    def verify_remote_object(
        self, bucket: str, key: str, expected_size: int | None = None, expected_sha256: str | None = None
    ) -> tuple[bool, str]:
        """Verify that an uploaded object exists in S3 (or local mirror) and matches size/checksum."""
        if self.mode == "s3":
            try:
                head = self.s3_client.head_object(Bucket=bucket, Key=key)
            except (ClientError, BotoCoreError) as exc:
                return False, f"S3 head_object failed: {redact_secrets(str(exc))}"
            size = int(head.get("ContentLength", -1))
            if expected_size is not None and size != expected_size:
                return False, f"Remote size mismatch: expected={expected_size}, got={size}"
            remote_sha = (head.get("Metadata") or {}).get("sha256")
            if expected_sha256 and remote_sha and remote_sha != expected_sha256:
                return False, "Remote SHA-256 metadata mismatch"
            return True, f"Verified in AWS S3 ({size} bytes)"

        obj = self._mock_object_path(bucket, key)
        if not obj.exists():
            return False, f"Cloud object missing at {obj}"
        size = obj.stat().st_size
        if expected_size is not None and size != expected_size:
            return False, f"Cloud mirror size mismatch: expected={expected_size}, got={size}"
        if expected_sha256:
            actual_sha = self._sha256(obj)
            if actual_sha != expected_sha256:
                return False, "Cloud mirror SHA-256 mismatch"
        return True, f"Verified in local S3 mirror ({size} bytes)"

    def download_backup(self, bucket: str, key: str, destination: Path) -> Path:
        """Download a backup object from S3 or local mirror to destination path."""
        destination.parent.mkdir(parents=True, exist_ok=True)
        if self.mode == "s3":
            self.s3_client.download_file(bucket, key, str(destination))
            return destination

        src = self._mock_object_path(bucket, key)
        if not src.exists():
            raise CloudStorageError(f"Backup object not found in local S3 mirror: {bucket}/{key}")
        shutil.copy2(src, destination)
        return destination

    def delete_remote_object(self, bucket: str, key: str) -> bool:
        """Delete an object from S3 or local mirror during retention pruning."""
        if self.mode == "s3":
            self.s3_client.delete_object(Bucket=bucket, Key=key)
            return True

        obj = self._mock_object_path(bucket, key)
        meta = self._mock_meta_path(bucket, key)
        deleted = False
        if obj.exists():
            obj.unlink()
            deleted = True
        if meta.exists():
            meta.unlink()
        return deleted

    def get_storage_usage_bytes(self) -> int:
        """Compute total cloud backup storage consumption in bytes."""
        if self.mode == "s3":
            try:
                paginator = self.s3_client.get_paginator("list_objects_v2")
                total = 0
                for page in paginator.paginate(
                    Bucket=self.settings.s3_bucket_name,
                    Prefix=self.settings.s3_prefix.strip("/"),
                ):
                    for item in page.get("Contents", []):
                        total += int(item.get("Size", 0))
                return total
            except (ClientError, BotoCoreError):
                return 0

        root = self.settings.local_s3_mock_root
        if not root.exists():
            return 0
        return sum(
            p.stat().st_size
            for p in root.rglob("*")
            if p.is_file() and not p.name.endswith(".s3meta.json")
        )

    def ensure_bucket_versioning_and_lifecycle(self) -> dict[str, Any]:
        """Configure S3 versioning and lifecycle transitions (Glacier / expiration) when in AWS S3 mode."""
        if self.mode != "s3":
            return {
                "mode": "local_mock",
                "versioning": "simulated_enabled",
                "lifecycle_rule": "transition_ia_30d_glacier_90d",
            }
        bucket = self.settings.s3_bucket_name
        self.s3_client.put_bucket_versioning(
            Bucket=bucket, VersioningConfiguration={"Status": "Enabled"}
        )
        self.s3_client.put_bucket_lifecycle_configuration(
            Bucket=bucket,
            LifecycleConfiguration={
                "Rules": [
                    {
                        "ID": "backup-tiering-rule",
                        "Status": "Enabled",
                        "Filter": {"Prefix": self.settings.s3_prefix.strip("/") + "/"},
                        "Transitions": [
                            {"Days": 30, "StorageClass": "STANDARD_IA"},
                            {"Days": 90, "StorageClass": "GLACIER"},
                        ],
                    }
                ]
            },
        )
        return {"mode": "s3", "bucket": bucket, "versioning": "Enabled", "lifecycle": "Configured"}

    @staticmethod
    def _sha256(file_path: Path) -> str:
        digest = hashlib.sha256()
        with file_path.open("rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
