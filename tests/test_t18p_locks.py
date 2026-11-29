"""P0b tests, enabled only for this explicitly authorized Windows scratch."""

import hashlib
import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError

from trading_system.platform import maintenance_io
from trading_system.platform.maintenance_io import FileReceipt, LockBusy, LockKind, MaintenanceFiles

_SCRATCH = Path("D:/TradingSystem_Development/T18-P0b-scratch-20261125")


@pytest.fixture
def files() -> Iterator[MaintenanceFiles]:
    if os.name != "nt" or os.environ.get("TS_T18_P0B_AUTHORIZED") != "1":
        pytest.skip("P0b requires its authorized Windows scratch")
    MaintenanceFiles.observe_root(_SCRATCH, str(uuid4()))
    root = _SCRATCH / uuid4().hex
    root.mkdir()
    control = MaintenanceFiles(root, MaintenanceFiles.observe_root(root, str(uuid4())))
    try:
        yield control
    finally:
        # This case owns only this newly created directory and its direct children.
        for path in root.iterdir():
            assert path.is_file() or path.is_symlink()
            path.unlink()
        root.rmdir()


def test_identity_receipts_are_bound_and_never_replaced(files: MaintenanceFiles) -> None:
    identity = files.create_identity()
    files.verify_identity(identity)
    with pytest.raises(FileExistsError):
        files.create_identity()
    files.verify_identity(identity)

    receipt = FileReceipt(
        root=files.expected,
        operation=str(uuid4()),
        evidence_sha256=hashlib.sha256(b"synthetic evidence").hexdigest(),
    )
    digest = files.create_receipt(receipt)
    with pytest.raises(FileExistsError):
        files.create_receipt(receipt)
    assert files.read_receipt(receipt.operation, digest) == receipt
    with pytest.raises(ValueError, match="digest mismatch"):
        files.read_receipt(receipt.operation, "0" * 64)
    with pytest.raises(ValueError):
        files.read_receipt("../identity.json", digest)
    wrong_root = files.expected.model_copy(update={"incarnation": str(uuid4())})
    with pytest.raises(ValueError, match="bound root"):
        files.create_receipt(receipt.model_copy(update={"root": wrong_root}))
    with pytest.raises(ValidationError):
        files.create_receipt(receipt.model_copy(update={"operation": "../other/receipt"}))
    assert len(list(files.root.iterdir())) == 2


def test_record_size_rejection_creates_no_files(
    files: MaintenanceFiles, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(maintenance_io, "_RECORD_LIMIT", 8)
    with pytest.raises(ValueError, match="size bound"):
        files.create_identity()
    assert list(files.root.iterdir()) == []


def test_hardlink_control_file_is_rejected_without_mutating_source(files: MaintenanceFiles) -> None:
    source = files.root / "sentinel"
    source.write_bytes(b"synthetic sentinel")
    os.link(source, files.root / "cas.lock")
    with pytest.raises(ValueError, match="Unsafe maintenance control file"):
        with files.lock("cas"):
            pytest.fail("hardlinked control file acquired")
    assert source.read_bytes() == b"synthetic sentinel"


def test_links_are_rejected_where_user_may_create_them(files: MaintenanceFiles) -> None:
    source = files.root / "sentinel"
    source.write_bytes(b"synthetic sentinel")
    link = files.root / "cas.lock"
    try:
        link.symlink_to(source)
    except OSError as error:
        if error.winerror == 1314:
            pytest.skip("Current Windows user cannot create symbolic links")
        raise
    with pytest.raises(ValueError, match="Unsafe maintenance control file"):
        with files.lock("cas"):
            pytest.fail("linked control file acquired")
    assert source.read_bytes() == b"synthetic sentinel"


def test_reparse_directory_cannot_bind_control_root(files: MaintenanceFiles) -> None:
    target = files.root / "target"
    junction = files.root / "junction"
    target.mkdir()
    try:
        subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(target)],
            check=True,
            capture_output=True,
            timeout=10,
        )
        assert junction.is_junction()
        with pytest.raises(ValueError, match="ordinary directories"):
            MaintenanceFiles.observe_root(junction, str(uuid4()))
        assert list(target.iterdir()) == []
    finally:
        if junction.is_junction():
            junction.rmdir()
        target.rmdir()


@pytest.mark.parametrize("kind", ("lifecycle", "operator", "cas"))
def test_lock_has_exclusive_ownership_and_releases_after_hard_exit(
    files: MaintenanceFiles, kind: LockKind
) -> None:
    program = """
import os
import sys
from pathlib import Path
from trading_system.platform.maintenance_io import FileIdentity, MaintenanceFiles

files = MaintenanceFiles(Path(sys.argv[1]), FileIdentity.model_validate_json(sys.argv[2]))
with files.lock(sys.argv[3]):
    print(os.getpid(), flush=True)
    sys.stdin.buffer.read(1)
    os._exit(77)
"""
    with subprocess.Popen(
        [
            sys.executable,
            "-B",
            "-c",
            program,
            str(files.root),
            files.expected.model_dump_json(),
            kind,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            assert child.stdout is not None
            # A separate reader bounds the wait if a worker never reaches its lock.
            with ThreadPoolExecutor(max_workers=1) as reader:
                ready = reader.submit(child.stdout.readline)
                try:
                    worker = ready.result(timeout=10).strip()
                    if not worker:
                        _, stderr = child.communicate(timeout=10)
                        pytest.fail(stderr or "Worker exited before taking the lock")
                    # Windows venv executables can launch the interpreter through a redirector.
                    assert worker.isdecimal() and int(worker) != os.getpid()
                except BaseException:
                    if child.stdin is not None:
                        child.stdin.close()
                    if child.poll() is None:
                        child.kill()
                    raise
            assert child.poll() is None
            with pytest.raises(LockBusy):
                with files.lock(kind):
                    pytest.fail("competing process acquired an owned lock")
            before = (files.root / f"{kind}.lock").stat()
            _, stderr = child.communicate(input="x", timeout=10)
            assert child.returncode == 77, stderr
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)

    with files.lock(kind):
        assert os.path.samestat(before, (files.root / f"{kind}.lock").stat())
