import sys

from trading_system.cli import main

sys.argv = [
    "system",
    "workflow-test",
    "--key",
    sys.argv[1],
    "--value",
    "7",
    "--max-attempts",
    "3",
    "--elapsed-seconds",
    "300",
    "--lease-seconds",
    "10",
    "--backoff-seconds",
    "2",
    "--limit",
    "3",
]
raise SystemExit(main())
