import hashlib
import os
import re
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import BinaryIO


class IntegrityError(ValueError):
    pass


class LocalCAS:
    def __init__(self, root: Path, *, read_sizes: Mapping[str, int] | None = None) -> None:
        if any(p.is_symlink() or p.is_junction() for p in (root, *root.parents)):
            raise IntegrityError("CAS root and ancestors cannot be links")
        self.root = root.resolve()
        self._read_sizes = None if read_sizes is None else dict(read_sizes)

    def _path(self, key: str) -> Path:
        if not re.fullmatch(r"sha256/[0-9a-f]{2}/[0-9a-f]{64}", key):
            raise ValueError("Invalid CAS storage key")
        if key.split("/")[1] != key[-64:-62]:
            raise ValueError("Invalid CAS hash prefix")
        path = self.root / key
        for component in (self.root, self.root / "sha256", path.parent, path):
            if component.is_symlink() or component.is_junction():
                raise IntegrityError("CAS links are forbidden")
        # The validated key has no absolute/traversal components; every path
        # component is checked for links above. Do not resolve a concurrently
        # appearing target: Windows may transiently return a \\?\ namespace,
        # which is the same physical root but fails lexical containment.
        if not path.is_relative_to(self.root):
            raise IntegrityError("CAS path escapes root")
        return path

    def put_bytes(self, content: bytes) -> str:
        from io import BytesIO

        return self._put(BytesIO(content))

    def put_file(self, source: Path) -> str:
        with source.open("rb") as stream:
            return self._put(stream)

    def _put(self, source: BinaryIO) -> str:
        self.root.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        temporary: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as stream:
                temporary = Path(stream.name)
                while chunk := source.read(1024 * 1024):
                    digest.update(chunk)
                    stream.write(chunk)
                stream.flush()
                os.fsync(stream.fileno())
            identity = digest.hexdigest()
            with temporary.open("rb") as verification:
                if hashlib.file_digest(verification, "sha256").hexdigest() != identity:
                    raise IntegrityError("Temporary CAS write failed verification")
            key = f"sha256/{identity[:2]}/{identity}"
            destination = self._path(key)
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                # Atomic no-clobber publication on NTFS and POSIX; same filesystem.
                os.link(temporary, destination)
            except FileExistsError:
                pass
            self.verify(key)
            return key
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def read(self, key: str) -> bytes:
        path = self._path(key)
        if self._read_sizes is None:
            content = path.read_bytes()
        else:
            size = self._read_sizes.get(key)
            if size is None:
                raise IntegrityError("CAS object is outside the admitted read inventory")
            with path.open("rb", buffering=0) as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or opened.st_size != size:
                    raise IntegrityError("CAS object size differs from the admitted read inventory")
                content = stream.read(size)
                if len(content) != size or os.fstat(stream.fileno()).st_size != size:
                    raise IntegrityError("CAS object size changed during the bounded read")
        if hashlib.sha256(content).hexdigest() != key.rsplit("/", 1)[-1]:
            raise IntegrityError("CAS content hash mismatch")
        return content

    def verify(self, key: str) -> None:
        self.read(key)
