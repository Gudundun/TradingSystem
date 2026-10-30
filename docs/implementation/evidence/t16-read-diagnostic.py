"""Read-only diagnosis of this task's retained TEST status failure; no credentials printed."""

import sys
from typing import Any

from sqlalchemy import text

from trading_system.cli import main
from trading_system.platform.cas import IntegrityError
from trading_system.platform.config import load_settings
from trading_system.platform.database import open_engine
from trading_system.platform.secrets import EnvironmentSecrets


def trace(frame: Any, event: str, arg: Any) -> Any:
    if event == "exception" and arg[0] is IntegrityError:
        print(frame.f_code.co_filename, frame.f_lineno, str(arg[1]))
    return trace


settings = load_settings()
if settings.environment.value != "TEST":
    raise ValueError("This diagnostic is restricted to this task's TEST records")
engine = open_engine(settings, EnvironmentSecrets())
with engine.begin() as c:
    run = c.scalar(text("""SELECT p.workflow_run_id FROM portfolio.accounting_publications p
        JOIN portfolio.accounting_events e ON e.id=p.event_id WHERE e.sequence=1
        ORDER BY p.published_at LIMIT 1"""))
engine.dispose()
sys.argv = ["system", "portfolio-accounting-status", "--run-id", str(run)]
sys.settrace(trace)
raise SystemExit(main())
