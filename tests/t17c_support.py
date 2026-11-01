"""T17-C TEST runtime support: one explicit, disposable PostgreSQL cluster.

The T17-A module is reused for the stateless process helpers (resolver,
provisioner invocation, identity checks, health and stop). Only the authorized
runtime root differs: T17-C clusters must live below its own runtime root and
must never fall into the T17-A root or a shared DEV/TEST provider. Every
cluster path is a new UUID child created by ``scripts/provision_postgres.py
--test-only``; no path is pre-created and no existing instance is attached.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from tests.t17a_support import (
    ClusterError,
    _check_source_separation,
    _health,
    _provision_test_cluster,
    _runner_temp,
    _stop,
    migrate,
    pg_bin,
)

RUNTIME_ROOT = Path(r"D:\TradingSystem_Development\T17-C-runtime-20261101")


def _authorized_runtime_root(environment: Mapping[str, str], platform: str | None = None) -> Path:
    """Accept only the fixed Windows T17-C root or an explicit safe CI root on Linux."""
    root = _runner_temp(environment)
    current = os.name if platform is None else platform
    if current == "nt":
        authorized = RUNTIME_ROOT.resolve(strict=True)
        if root != authorized:
            raise ClusterError("RUNNER_TEMP must be the authorized T17-C runtime root")
    elif current == "posix":
        _check_source_separation(root)
    else:
        raise ClusterError("Unsupported platform for T17-C runtime root")
    return root


@contextmanager
def cluster(revision: str = "head") -> Iterator[dict[str, str]]:
    """Provision one dedicated TEST cluster, migrate it, and return its full env."""
    environment = dict(os.environ)
    parent = _authorized_runtime_root(environment)
    identity = uuid4()
    root = parent / ("cluster-" + str(identity))
    if root.exists():
        raise ClusterError("Refusing an existing cluster path")
    # The existing provisioner requires a non-existent root and creates it
    # exactly once. A random UUID reserves a new path without pre-creating it.
    _check_source_separation(root)
    bin_dir = pg_bin(environment)
    try:
        child = _provision_test_cluster(root, bin_dir, environment)
        migrate(child, revision)
        if revision == "head":
            _health(child)
        yield child
    except BaseException:
        # Keep the complete cluster and logs; stop only the process started here.
        if (root / "cluster").is_dir():
            try:
                stop_environment = {
                    **environment,
                    "TS_DB_PASSWORD": "",
                    "TS_T05_ADMIN_PASSWORD_FILE": str(root / ".admin-password"),
                }
                _stop(root, bin_dir, stop_environment)
            except ClusterError:
                pass
        raise
    else:
        _stop(root, bin_dir, child)


__all__ = ["ClusterError", "RUNTIME_ROOT", "cluster", "migrate", "pg_bin"]
