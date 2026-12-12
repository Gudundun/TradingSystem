from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.engine import URL

from trading_system.platform.config import Settings
from trading_system.platform.secrets import SecretProvider

SCHEMAS = (
    "de",
    "research",
    "thesis",
    "decision",
    "pcr",
    "approval",
    "execution",
    "portfolio",
    "monitoring",
    "workflow",
    "governance",
    "learning",
    "model",
    "platform",
)
BOOTSTRAP_REVISION = "0026_scheduler"


class ManagedDatabaseRequiresAdmission(ValueError):
    """An ordinary application entrance points to a maintained database."""


def verify_database(connection: Connection, settings: Settings) -> None:
    verify_database_identity(connection, settings)
    require_unmanaged_database(connection)


def require_unmanaged_database(connection: Connection) -> None:
    if connection.scalar(
        text("""
            SELECT to_regclass('platform.maintenance_gate') IS NOT NULL
                OR to_regclass('platform.maintenance_events') IS NOT NULL
        """)
    ):
        raise ManagedDatabaseRequiresAdmission("Database requires T18 maintenance admission")


def verify_database_identity(connection: Connection, settings: Settings) -> None:
    identity = connection.execute(
        text("SELECT current_database(), current_user, current_setting('server_version_num')")
    ).one()
    if identity[0] != settings.database or identity[1] != settings.db_user:
        raise ValueError("Database identity mismatch")
    if not 180000 <= int(identity[2]) < 190000:
        raise ValueError("PostgreSQL 18 is required")
    elevated = connection.scalar(
        text(
            "SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication "
            "FROM pg_roles WHERE rolname = current_user"
        )
    )
    if elevated:
        raise ValueError("Bootstrap application identity must not have elevated privileges")


def open_engine(settings: Settings, secrets: SecretProvider) -> Engine:
    settings.require_bootstrap_environment()
    url = URL.create(
        "postgresql+psycopg",
        username=settings.db_user,
        password=secrets.get("TS_DB_PASSWORD").get_secret_value(),
        host=settings.db_host,
        port=settings.db_port,
        database=settings.database,
    )
    return create_engine(url, hide_parameters=True, connect_args={"connect_timeout": 3})
