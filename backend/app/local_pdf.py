"""Private, immutable, single-host PDF store for the local text-only trial."""
import hashlib
import io
import os
from pathlib import Path
import re
import stat
import tempfile
from uuid import UUID

from .media_storage import StorageError
from .report_pdf import MAX_PDF


def configured(settings):
    return (settings.safesphere_profile == "hackathon" and settings.gemini_free_text_only
            and settings.ai_real_provider == "gemini_free" and settings.gemini_free_real_content_enabled
            and settings.media_storage_provider == "local_pdf")


class LocalPDF:
    def __init__(self, settings):
        if not configured(settings) or not hasattr(os, "O_NOFOLLOW"):
            raise StorageError("Local PDF storage requires the Linux text-only profile")
        self.root = Path.home() / ".safesphere-reports"
        try:
            self.root.mkdir(mode=0o700, exist_ok=True)
            info = self.root.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise StorageError("Use an owner-only report directory")
        except OSError:
            raise StorageError("Private PDF directory unavailable") from None

    def _path(self, key, sha, size, mime):
        if (mime != "application/pdf" or type(size) is not int or not 0 < size <= MAX_PDF
                or not re.fullmatch(r"[a-f0-9]{64}", sha) or not isinstance(key, str)):
            raise StorageError("Invalid local PDF descriptor")
        parts = key.split("/")
        if (len(parts) != 8 or parts[0] != "local_pdf" or parts[1:6:2] != ["workspaces","connections","reports"]
                or parts[-1] != sha + ".pdf"):
            raise StorageError("Invalid local report key")
        for value in parts[2:7:2]:
            try:
                if str(UUID(value)) != value:
                    raise ValueError
            except ValueError:
                raise StorageError("Invalid report scope") from None
        # No path component comes from a title or an external filename.
        return self.root / (hashlib.sha256(key.encode()).hexdigest() + ".pdf")

    @staticmethod
    def _verify(raw, sha, size):
        if len(raw) != size or not raw.startswith(b"%PDF-") or hashlib.sha256(raw).hexdigest() != sha:
            raise StorageError("Local PDF integrity check failed")

    def put_verified(self, key, source, sha, size, mime):
        path = self._path(key, sha, size, mime)
        raw = source.read(size + 1)
        self._verify(raw, sha, size)
        try:
            with tempfile.NamedTemporaryFile(dir=self.root) as tmp:
                tmp.write(raw)
                tmp.flush()
                os.fsync(tmp.fileno())
                try:
                    os.link(tmp.name, path)
                except FileExistsError:
                    pass  # Idempotent only if the immutable bytes still match.
            self.open_verified(key, sha, size, mime).close()
        except OSError:
            raise StorageError("Private PDF write failed") from None

    def open_verified(self, key, sha, size, mime, selection=None):
        if selection is not None:
            raise StorageError("Partial document reads are disabled")
        path = self._path(key, sha, size, mime)
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise StorageError("Private PDF permissions invalid")
                raw = stream.read(size + 1)
        except OSError:
            raise StorageError("Private PDF unavailable") from None
        self._verify(raw, sha, size)
        return io.BytesIO(raw)
