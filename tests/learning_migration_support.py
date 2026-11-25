"""T22 additions and dedicated PostgreSQL runtime for standard CI."""

import os
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

from tests.t17c_support import cluster

LEARNING_TABLES = {
    ("learning", name) for name in ("inputs", "results", "publications", "outbox", "horizons")
}


@contextmanager
def learning_ci_cluster(revision: str = "head") -> Iterator[dict[str, str]]:
    """Use the CI-only authorization and the existing TEST-only provisioner."""
    if os.name != "posix" or os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("T22 provisioning requires the standard GitHub Actions TEST runner")
    # cluster checks the explicit RUNNER_TEMP and source separation before
    # invoking the provisioner with --test-only.
    with cluster(revision) as environment:
        yield environment
