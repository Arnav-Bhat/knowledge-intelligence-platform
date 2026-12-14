"""Persistent source-document file storage subsystem."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import uuid
from pathlib import Path
from time import time
from typing import BinaryIO

from app.core.config import settings as default_settings
from app.core.exceptions import AppException, DocumentValidationError

logger = logging.getLogger(__name__)


def _io_path(path: Path) -> Path:
    """Allow long absolute paths for nested workspace and version IDs on Windows."""
    value = str(path)
    if os.name != "nt" or value.startswith("\\\\?\\"):
        return path
    if value.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + value[2:])
    return Path("\\\\?\\" + value)


class LocalDocumentStorage:
    """Safe, atomic, workspace-scoped local file storage for raw uploaded documents."""

    def __init__(self, base_dir: str | Path | None = None) -> None:
        raw_path = base_dir or default_settings.document_storage_dir
        self._base_dir = Path(raw_path).resolve()
        _io_path(self._base_dir).mkdir(parents=True, exist_ok=True)

    def _resolve_safe_path(
        self, workspace_id: str, document_id: str, filename: str
    ) -> Path:
        """Resolve and validate target file path resides strictly within base_dir."""
        for part in (workspace_id, document_id, filename):
            if not part or ".." in part or "/" in part or "\\" in part:
                raise ValueError(f"Path traversal sequence detected in '{part}'.")

        clean_ws = Path(workspace_id).name
        clean_doc = Path(document_id).name
        clean_file = Path(filename).name

        target_dir = (self._base_dir / clean_ws / clean_doc).resolve()
        target_path = (target_dir / clean_file).resolve()

        if not target_path.is_relative_to(self._base_dir):
            raise ValueError(
                f"Path traversal detected: path '{target_path}' escapes base directory."
            )

        return target_path

    def disk_usage(self) -> tuple[int, int]:
        usage = shutil.disk_usage(_io_path(self._base_dir))
        return usage.total, usage.free

    def purge_demo_workspace(self, workspace_id: str) -> None:
        if not re.fullmatch(r"demo_[0-9a-f]{24}", workspace_id):
            raise ValueError("A demo workspace is required.")
        path = self._base_dir / workspace_id
        if path.is_symlink() or path.resolve().parent != self._base_dir:
            raise ValueError("Invalid demo storage path.")
        if path.is_dir():
            shutil.rmtree(_io_path(path))

    def require_space(self, write_bytes: int, reserved_free_bytes: int) -> None:
        if self.disk_usage()[1] - write_bytes < reserved_free_bytes:
            raise AppException(
                "The server does not have enough free disk space to accept this file.",
                code="insufficient_disk_space",
                status_code=507,
            )

    def retain_upload(
        self,
        workspace_id: str,
        filename: str,
        stream: BinaryIO,
        *,
        version: str,
        max_bytes: int,
        free_disk_bytes: int,
    ) -> tuple[str, str, int]:
        """Retain upload blocks atomically and derive a content-addressed identity."""
        self.require_space(0, free_disk_bytes)
        temporary = _io_path(
            self._resolve_safe_path(
                workspace_id, "_incoming", f"{uuid.uuid4().hex}.upload"
            )
        )
        temporary.parent.mkdir(parents=True, exist_ok=True)
        content_hash = hashlib.sha256()
        size = 0
        try:
            with temporary.open("xb") as output:
                while block := stream.read(1024 * 1024):
                    size += len(block)
                    if size > max_bytes:
                        raise AppException(
                            "The file or batch exceeds the configured upload limit.",
                            code="upload_too_large",
                            status_code=413,
                        )
                    self.require_space(len(block), free_disk_bytes)
                    content_hash.update(block)
                    output.write(block)
                if not size:
                    raise DocumentValidationError("Uploaded file is empty.")
                output.flush()
                os.fsync(output.fileno())
            document_id = content_hash.hexdigest()
            target = self._version_path(workspace_id, document_id, filename, version)
            _io_path(target.parent).mkdir(parents=True, exist_ok=True)
            temporary.replace(_io_path(target))
            return document_id, str(target.relative_to(self._base_dir)), size
        finally:
            temporary.unlink(missing_ok=True)

    def save_file(
        self,
        workspace_id: str,
        document_id: str,
        filename: str,
        content: bytes,
        *,
        version: str | None = None,
    ) -> str:
        """Atomically persist raw document bytes to disk.

        Writes to a temporary file in the target directory and renames atomically,
        preventing partial or corrupted files from being exposed on interrupted writes.
        Returns the relative path to base_dir as a string.
        """
        target_path = self._resolve_safe_path(workspace_id, document_id, filename)
        if version is not None:
            if not version.isalnum():
                raise ValueError("Invalid source version identifier.")
            target_path = self._version_path(
                workspace_id, document_id, filename, version
            )
        target_dir = _io_path(target_path.parent)
        target_dir.mkdir(parents=True, exist_ok=True)

        temp_name = f".tmp_{uuid.uuid4().hex}"
        temp_path = target_dir / temp_name

        try:
            with open(temp_path, "wb") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())

            # Atomic replace on modern operating systems
            temp_path.replace(_io_path(target_path))
            logger.debug(
                "Persisted source document: workspace=%s doc=%s bytes=%d",
                workspace_id[:8],
                document_id[:8],
                len(content),
            )
            return str(target_path.relative_to(self._base_dir))
        except Exception:
            if temp_path.exists():
                with contextlib.suppress(OSError):
                    temp_path.unlink()
            raise

    def read_file(
        self,
        workspace_id: str,
        document_id: str,
        filename: str,
        *,
        file_path: str | None = None,
    ) -> bytes:
        """Read and return raw bytes of stored document."""
        with self.open_file(
            workspace_id, document_id, filename, file_path=file_path
        ) as source:
            return source.read()

    def open_file(
        self,
        workspace_id: str,
        document_id: str,
        filename: str,
        *,
        file_path: str | None = None,
    ) -> BinaryIO:
        target_path = self._resolve_retained_path(
            workspace_id, document_id, filename, file_path
        )
        return _io_path(target_path).open("rb")

    def file_exists(
        self,
        workspace_id: str,
        document_id: str,
        filename: str,
        *,
        file_path: str | None = None,
    ) -> bool:
        """Check if stored document file exists on disk."""
        try:
            target_path = self._resolve_retained_path(
                workspace_id, document_id, filename, file_path
            )
            return _io_path(target_path).is_file()
        except ValueError:
            return False

    def delete_file(
        self,
        workspace_id: str,
        document_id: str,
        filename: str,
        *,
        file_path: str | None = None,
    ) -> bool:
        """Delete stored file and prune empty parent directories."""
        try:
            target_path = self._resolve_retained_path(
                workspace_id, document_id, filename, file_path
            )
            target_path = _io_path(target_path)
            if not target_path.exists():
                return False
            target_path.unlink()
            # Prune empty doc dir if empty
            parent_doc_dir = target_path.parent
            if parent_doc_dir.exists() and not any(parent_doc_dir.iterdir()):
                parent_doc_dir.rmdir()
            return True
        except (OSError, ValueError):
            logger.warning("Could not remove a retained document source.")
            return False

    def _version_path(
        self, workspace_id: str, document_id: str, filename: str, version: str
    ) -> Path:
        initial = self._resolve_safe_path(workspace_id, document_id, filename)
        path = (initial.parent / version / initial.name).resolve()
        if not path.is_relative_to(initial.parent):
            raise ValueError("Stored source path escapes its document directory.")
        return path

    def relative_version_path(
        self, workspace_id: str, document_id: str, filename: str, version: str
    ) -> str:
        return str(
            self._version_path(
                workspace_id, document_id, filename, version
            ).relative_to(self._base_dir)
        )

    def remove_abandoned_uploads(self, workspace_id: str, tracked: set[str]) -> int:
        """Prune old upload staging files that never became accepted records."""
        workspace = self._resolve_safe_path(
            workspace_id, "_incoming", "probe"
        ).parent.parent
        cutoff = time() - 86400
        removed = 0
        candidates = (
            *_io_path(workspace).glob("_incoming/*.upload"),
            *_io_path(workspace).glob("*/job*/*"),
        )
        for path in candidates:
            if path.is_symlink():
                continue
            original = workspace / path.relative_to(_io_path(workspace))
            if (
                original.name.endswith(".upload")
                and original.parent.name == "_incoming"
            ):
                identity = original.stem
            else:
                identity = original.parent.name.removeprefix("job")
            if len(identity) != 32 or any(
                char not in "0123456789abcdef" for char in identity
            ):
                continue
            try:
                if (
                    original.resolve().is_relative_to(workspace)
                    and path.is_file()
                    and str(original.relative_to(self._base_dir)) not in tracked
                    and path.stat().st_mtime < cutoff
                ):
                    path.unlink()
                    removed += 1
            except OSError:
                logger.warning("Could not remove an abandoned upload file.")
        return removed

    def _resolve_retained_path(
        self, workspace_id: str, document_id: str, filename: str, file_path: str | None
    ) -> Path:
        initial = self._resolve_safe_path(workspace_id, document_id, filename)
        if not file_path:
            return initial
        path = (self._base_dir / file_path).resolve()
        if not path.is_relative_to(initial.parent) or path.name != initial.name:
            raise ValueError("Stored source path escapes its document directory.")
        return path


_default_storage: LocalDocumentStorage | None = None


def get_document_storage() -> LocalDocumentStorage:
    """Return singleton LocalDocumentStorage."""
    global _default_storage  # noqa: PLW0603
    if _default_storage is None:
        _default_storage = LocalDocumentStorage()
    return _default_storage
