"""CAS writes scoped to one admitted database transaction and resource."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

from trading_system.platform.cas import LocalCAS
from trading_system.platform.maintenance_contracts import CASIdentity
from trading_system.platform.maintenance_io import MaintenanceFiles
from trading_system.platform.maintenance_permit import MaintenancePermit, recheck_maintenance_permit


def verify_maintenance_cas(
    identity: CASIdentity, *, read_sizes: Mapping[str, int] | None = None
) -> LocalCAS:
    root = Path(identity.root)
    cas = LocalCAS(root, read_sizes=read_sizes)
    info = cas.root.stat()
    if (
        cas.root != root
        or not cas.root.is_dir()
        or f"{info.st_dev}:{info.st_ino}" != identity.file_identity
    ):
        raise ValueError("CAS root differs from its admitted Windows identity")
    return cas


class MaintenanceCAS:
    def __init__(
        self,
        files: MaintenanceFiles,
        control_digest: str,
        permit: MaintenancePermit,
    ) -> None:
        if files.expected.incarnation != permit.resource.incarnation:
            raise ValueError("CAS control and database admission belong to different resources")
        self._files = files
        self._control_digest = control_digest
        self._permit = permit

    @contextmanager
    def _writer(self) -> Iterator[LocalCAS]:
        permit = self._permit
        recheck_maintenance_permit(permit.connection, permit)
        with self._files.lock("cas", self._control_digest):
            recheck_maintenance_permit(permit.connection, permit)
            yield verify_maintenance_cas(permit.resource.cas)

    def put_bytes(self, content: bytes) -> str:
        with self._writer() as cas:
            return cas.put_bytes(content)

    def put_file(self, source: Path) -> str:
        with self._writer() as cas:
            return cas.put_file(source)
