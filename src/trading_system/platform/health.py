import platform
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import Settings
from trading_system.platform.database import (
    BOOTSTRAP_REVISION,
    ManagedDatabaseRequiresAdmission,
    open_engine,
    verify_database,
)
from trading_system.platform.secrets import SecretProvider


def check_health(settings: Settings, secrets: SecretProvider) -> dict[str, Any]:
    settings.require_bootstrap_environment()
    checks: dict[str, object] = {"configuration": {"ok": True}}
    try:
        engine = open_engine(settings, secrets)
        try:
            with engine.connect() as connection:
                checks["database"] = {"ok": True}
                try:
                    verify_database(connection, settings)
                    checks["identity"] = {"ok": True}
                except ManagedDatabaseRequiresAdmission:
                    checks["identity"] = {
                        "ok": False,
                        "reason": "MAINTENANCE_ADMISSION_REQUIRED",
                    }
                except Exception:
                    checks["identity"] = {"ok": False, "reason": "DATABASE_IDENTITY_REJECTED"}
                if checks["identity"] == {"ok": True}:
                    try:
                        revision = connection.execute(
                            text("SELECT version_num FROM alembic_version")
                        ).scalar()
                        checks["revision"] = (
                            {"ok": True, "revision": revision}
                            if revision == BOOTSTRAP_REVISION
                            else {"ok": False, "reason": "REVISION_MISMATCH"}
                        )
                    except ProgrammingError as exc:
                        reason = (
                            "REVISION_NOT_INITIALIZED"
                            if getattr(exc.orig, "sqlstate", None) == "42P01"
                            else "REVISION_UNREADABLE"
                        )
                        checks["revision"] = {"ok": False, "reason": reason}
                    except Exception:
                        checks["revision"] = {"ok": False, "reason": "REVISION_UNREADABLE"}
        finally:
            engine.dispose()
    except Exception as exc:
        # Driver exception messages may contain connection secrets: emit category only.
        checks["database"] = {"ok": False, "failure_category": type(exc).__name__}
    if checks.get("identity") != {"ok": True}:
        checks["storage"] = {"ok": False, "reason": "DATABASE_ADMISSION_UNPROVED"}
    else:
        try:
            settings.storage_path.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(
                prefix="health-", dir=settings.storage_path
            ) as directory:
                cas = LocalCAS(Path(directory))
                key = cas.put_bytes(b"TradingSystem health probe")
                cas.verify(key)
            checks["storage"] = {"ok": True}
        except Exception as exc:
            checks["storage"] = {"ok": False, "failure_category": type(exc).__name__}
    return {
        "ok": all(isinstance(c, dict) and c["ok"] for c in checks.values()),
        "environment": settings.environment.value,
        "identity": {
            "database": settings.database,
            "db_user": settings.db_user,
            "storage_namespace": settings.environment.value.lower(),
            "python": platform.python_version(),
        },
        "checks": checks,
    }
