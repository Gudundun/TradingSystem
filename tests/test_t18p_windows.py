"""Exercise a Windows root and an actual independent registered writer."""

import os
import subprocess
import sys
from datetime import timedelta

import pytest

from trading_system.platform.maintenance_windows import (
    observe_windows_root,
    verify_windows_root,
    windows_processes_ended,
)


@pytest.mark.skipif(os.name != "nt", reason="Windows process identity")
def test_windows_root_and_registered_writer_exit() -> None:
    with subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
        stdin=subprocess.PIPE,
    ) as writer:
        try:
            root = observe_windows_root("a" * 40, (writer.pid,))
            assert root.pid == os.getpid()
            verify_windows_root(root)
            assert not windows_processes_ended(root.workers)
            old = root.workers[0]
            assert windows_processes_ended(
                (old.model_copy(update={"started_at": old.started_at - timedelta(seconds=1)}),)
            )
            wrong_root = root.model_copy(update={"started_at": root.started_at - timedelta(1)})
            with pytest.raises(ValueError, match="recorded group"):
                verify_windows_root(wrong_root)
        finally:
            writer.kill()
            writer.wait(timeout=10)
    assert windows_processes_ended(root.workers)
