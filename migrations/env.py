from alembic import context

from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine, verify_database
from trading_system.platform.secrets import EnvironmentSecrets

if context.is_offline_mode():
    raise RuntimeError("Bootstrap migrations require an identified DEV/TEST database")

settings = load_settings()
engine = open_engine(settings, EnvironmentSecrets())
try:
    with engine.connect() as connection:
        verify_database(connection, settings)
        connection.commit()
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()
finally:
    engine.dispose()
