"""Check the actual PostgreSQL cluster before starting or closing a session."""

from pathlib import Path

from sqlalchemy import Connection, text

from trading_system.platform.maintenance_contracts import ClusterIdentity


def verify_maintenance_cluster(connection: Connection, expected: ClusterIdentity) -> None:
    system_identifier, data_directory = connection.execute(
        text("""
            SELECT system_identifier, data_directory FROM platform.maintenance_cluster_identity_v2()
        """)
    ).one()
    actual, declared = Path(data_directory), Path(expected.data_directory)
    if (
        system_identifier != expected.system_identifier
        or actual != declared
        or not declared.is_absolute()
        or any(p.is_symlink() or p.is_junction() for p in (declared, *declared.parents))
        or not declared.is_dir()
    ):
        raise ValueError("Active PostgreSQL physical identity differs from the admitted resource")
