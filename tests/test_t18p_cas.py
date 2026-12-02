from pathlib import Path
from unittest.mock import Mock

import pytest

from tests.test_t18p_contracts import resource
from trading_system.platform import maintenance_cas
from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_io import LockBusy, MaintenanceFiles
from trading_system.platform.maintenance_permit import MaintenancePermit


def test_maintenance_cas_checks_lock_transaction_and_physical_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = resource()
    root = tmp_path / "objects"
    control = tmp_path / "control"
    root.mkdir()
    control.mkdir()
    files = MaintenanceFiles(control, MaintenanceFiles.observe_root(control, identity.incarnation))
    digest = files.create_identity()
    info = root.stat()
    permit = Mock(
        spec=MaintenancePermit,
        resource=identity.model_copy(
            update={
                "cas": identity.cas.model_copy(
                    update={"root": str(root), "file_identity": f"{info.st_dev}:{info.st_ino}"}
                )
            }
        ),
        connection=Mock(),
    )
    recheck = Mock()
    monkeypatch.setattr(maintenance_cas, "recheck_maintenance_permit", recheck)
    cas = maintenance_cas.MaintenanceCAS(files, digest, permit)
    with files.lock("cas", digest), pytest.raises(LockBusy):
        cas.put_bytes(b"competing")
    assert not list(root.iterdir())
    assert recheck.call_count == 1

    recheck.side_effect = [None, ValueError("lost transaction")]
    with pytest.raises(ValueError, match="lost transaction"):
        cas.put_bytes(b"revoked")
    assert not list(root.iterdir())

    recheck.side_effect = None
    assert LocalCAS(root).read(cas.put_bytes(b"synthetic")) == b"synthetic"
    permit.resource = permit.resource.model_copy(
        update={"cas": permit.resource.cas.model_copy(update={"file_identity": "wrong:identity"})}
    )
    with pytest.raises(ValueError, match="admitted Windows identity"):
        cas.put_bytes(b"wrong root")
