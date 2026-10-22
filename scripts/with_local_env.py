"""Run a command with one explicit external DEV/TEST credential file, without echoing it."""

import argparse
import os
import subprocess
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--environment", choices=["DEV", "TEST"], required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    injected = {}
    file = args.root / f".{args.environment.lower()}.env"
    for line in file.read_text(encoding="utf-8").splitlines():
        key, value = line.split("=", 1)
        if key not in {
            "TS_ENVIRONMENT",
            "TS_DB_HOST",
            "TS_DB_PORT",
            "TS_DB_PASSWORD",
            "TS_STORAGE_ROOT",
        }:
            raise ValueError("Unexpected local injection key")
        injected[key] = value
    if injected.get("TS_ENVIRONMENT") != args.environment:
        raise ValueError("Credential file environment mismatch")
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("A command is required")
    return subprocess.run(command, env={**os.environ, **injected}, check=False).returncode


if __name__ == "__main__":
    raise SystemExit(main())
