"""Local file controls for cooperative T18 maintenance processes."""

import errno
import hashlib
import os
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from trading_system.platform.maintenance_contracts import Hash, MaintenanceValue, Nonce

LockKind = Literal["lifecycle", "operator", "cas"]
_LOCKS = {"lifecycle": "lifecycle.lock", "operator": "operator.lock", "cas": "cas.lock"}
_RECORD_LIMIT = 8192


class LockBusy(RuntimeError):
    """A cooperating process owns the requested lock."""


class FileIdentity(MaintenanceValue):
    device: int
    node: int
    incarnation: Nonce


class FileReceipt(MaintenanceValue):
    root: FileIdentity
    operation: Nonce
    evidence_sha256: Hash


def _reparse(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _checked_root(root: Path) -> os.stat_result:
    if not root.is_absolute() or ".." in root.parts or str(root).startswith("\\\\"):
        raise ValueError("Maintenance control root must be an absolute local path")
    for directory in (*reversed(root.parents), root):
        info = directory.lstat()
        if _reparse(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("Maintenance control path must use ordinary directories")
    if root.resolve(strict=True) != root:
        raise ValueError("Maintenance control root must be canonical")
    return root.stat()


def _check_file(path: Path, descriptor: int) -> os.stat_result:
    named = path.lstat()
    if _reparse(named):
        raise ValueError("Maintenance control file is a reparse point")
    named = path.stat()
    opened = os.fstat(descriptor)
    if (
        not stat.S_ISREG(opened.st_mode)
        or named.st_nlink != 1
        or not os.path.samestat(named, opened)
    ):
        raise ValueError("Maintenance control file identity mismatch")
    return opened


def _take_lock(descriptor: int) -> None:
    try:
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        elif os.name == "posix":
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            raise RuntimeError("Unsupported maintenance lock platform")
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EAGAIN):
            raise LockBusy("Maintenance lock is held") from error
        raise


class MaintenanceFiles:
    """Use fixed file names in an already-approved, bound control root."""

    def __init__(self, root: Path, expected: FileIdentity) -> None:
        self.root = root
        self.expected = FileIdentity.model_validate(expected.model_dump())
        self._check_root()

    @staticmethod
    def observe_root(root: Path, incarnation: str) -> FileIdentity:
        found = _checked_root(root)
        if found.st_ino == 0:
            raise ValueError("Maintenance control root has no stable file identity")
        return FileIdentity(device=found.st_dev, node=found.st_ino, incarnation=incarnation)

    def _check_root(self) -> None:
        if self.observe_root(self.root, self.expected.incarnation) != self.expected:
            raise ValueError("Maintenance control root identity mismatch")

    def _open(self, path: Path, flags: int) -> int:
        self._check_root()
        if path.exists() or path.is_symlink():
            info = path.lstat()
            if _reparse(info) or not stat.S_ISREG(info.st_mode) or path.stat().st_nlink != 1:
                raise ValueError("Unsafe maintenance control file")
        descriptor = os.open(
            path, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600
        )
        try:
            _check_file(path, descriptor)
            self._check_root()
        except BaseException:
            os.close(descriptor)
            raise
        return descriptor

    @contextmanager
    def lock(self, kind: LockKind) -> Iterator[None]:
        # Keep the fixed inode after release. Closing the descriptor releases the OS lock.
        path = self.root / _LOCKS[kind]
        descriptor = self._open(path, os.O_CREAT | os.O_RDWR)
        try:
            if _check_file(path, descriptor).st_size:
                raise ValueError("Maintenance lock file must be empty")
            _take_lock(descriptor)
            _check_file(path, descriptor)
            self._check_root()
            yield
        finally:
            os.close(descriptor)

    def create_identity(self) -> str:
        return self._publish(self.root / "identity.json", self.expected)

    def verify_identity(self, digest: str) -> None:
        data = self._read(self.root / "identity.json", digest)
        if FileIdentity.model_validate_json(data) != self.expected:
            raise ValueError("Maintenance identity record does not match the bound root")

    def create_receipt(self, receipt: FileReceipt) -> str:
        receipt = FileReceipt.model_validate(receipt.model_dump())
        if receipt.root != self.expected:
            raise ValueError("Maintenance receipt does not match the bound root")
        return self._publish(self.root / f"receipt-{receipt.operation}.json", receipt)

    def read_receipt(self, operation: str, digest: str) -> FileReceipt:
        # Validate the operation identifier before deriving a path.
        if str(UUID(operation)) != operation:
            raise ValueError("Invalid maintenance operation identifier")
        receipt = FileReceipt.model_validate_json(
            self._read(self.root / f"receipt-{operation}.json", digest)
        )
        if receipt.root != self.expected or receipt.operation != operation:
            raise ValueError("Maintenance receipt identity mismatch")
        return receipt

    def _read(self, path: Path, digest: str) -> bytes:
        with os.fdopen(self._open(path, os.O_RDONLY), "rb") as stream:
            data = stream.read(_RECORD_LIMIT + 1)
        if len(data) > _RECORD_LIMIT or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Maintenance evidence size or digest mismatch")
        return data

    def _publish(self, path: Path, record: MaintenanceValue) -> str:
        payload = record.model_dump_json().encode("utf-8")
        if len(payload) > _RECORD_LIMIT:
            raise ValueError("Maintenance record exceeds its size bound")
        self._check_root()
        temporary = self.root / f".{uuid4().hex}.pending"
        descriptor = self._open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            self._check_root()
            os.link(temporary, path)
        except Exception as error:
            try:
                temporary.unlink()
            except OSError as cleanup:
                raise ExceptionGroup(
                    "Maintenance publication and cleanup failed", [error, cleanup]
                ) from None
            raise
        temporary.unlink()
        return hashlib.sha256(payload).hexdigest()
