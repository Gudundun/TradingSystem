"""One local quality gate; invoke via with_local_env.py using TEST credentials."""

import os
import subprocess

from trading_system.platform.secrets import EnvironmentSecrets, SecretRedactor


def main() -> int:
    if os.environ.get("TS_ENVIRONMENT") != "TEST":
        raise SystemExit("Verification requires explicit TEST environment")
    redactor = SecretRedactor((EnvironmentSecrets().get("TS_DB_PASSWORD"),))
    commands = [
        ["uv", "sync", "--locked"],
        ["uv", "run", "--locked", "ruff", "check", "src", "tests", "migrations", "scripts"],
        [
            "uv",
            "run",
            "--locked",
            "ruff",
            "format",
            "--check",
            "src",
            "tests",
            "migrations",
            "scripts",
        ],
        ["uv", "run", "--locked", "mypy"],
        ["uv", "run", "--locked", "pytest", "-q"],
        ["uv", "run", "--locked", "system", "health"],
        ["uv", "run", "--locked", "pre-commit", "run", "--all-files"],
        ["git", "diff", "--check"],
    ]
    for command in commands:
        print("COMMAND " + " ".join(command), flush=True)
        result = subprocess.run(command, capture_output=True, text=True, check=False)
        print(redactor.redact(result.stdout + result.stderr), end="", flush=True)
        print(f"EXIT {result.returncode}", flush=True)
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
