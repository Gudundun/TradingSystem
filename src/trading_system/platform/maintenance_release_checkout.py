"""Observe the source that loaded the T18 application and release controller."""

import os
import subprocess
from pathlib import Path


def maintenance_checkout_identity() -> tuple[str, str]:
    checkout = Path(__file__).resolve(strict=True).parents[3]
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(checkout), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
            env=environment,
        ).stdout.strip()

    try:
        commit = git("rev-parse", "--verify", "HEAD")
        tree = git("rev-parse", "--verify", "HEAD^{tree}")
        if (
            Path(git("rev-parse", "--show-toplevel")).resolve(strict=True) != checkout
            or git("status", "--porcelain", "--untracked-files=all")
            or git("rev-parse", "--verify", "HEAD") != commit
        ):
            raise ValueError("Managed maintenance requires a clean, unchanged source checkout")
    except OSError, subprocess.SubprocessError:
        raise ValueError("Managed maintenance checkout identity could not be observed") from None
    return commit, tree
