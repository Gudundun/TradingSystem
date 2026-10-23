"""Check private subprocess results without pytest assertion introspection."""

import os
from subprocess import CompletedProcess

import pytest


def require_private_result(result: CompletedProcess[str], *, expected: int = 0) -> str:
    output = result.stdout + result.stderr
    password = os.environ.get("TS_DB_PASSWORD", "")
    if password and password in output:
        pytest.fail("Private subprocess output contained a protected value", pytrace=False)
    if result.returncode != expected:
        pytest.fail("Private subprocess returned an unexpected exit code", pytrace=False)
    return output
