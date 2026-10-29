"""OS account capture rejects caller labels and malformed process identity output."""

import ctypes
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from trading_system.platform import local_operator


def system_directory(buffer: Any, length: int) -> int:
    buffer.value = "C:/Windows/System32"
    return len(buffer.value)


@pytest.fixture(autouse=True)
def windows_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(GetSystemDirectoryW=system_directory)),
        raising=False,
    )


def test_windows_sid_is_captured_from_os_not_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_operator, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("USERNAME", "forged-caller")

    def run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert args[0].replace("\\", "/") == "C:/Windows/System32/whoami.exe"
        assert args[1:] == ["/user", "/fo", "csv", "/nh"]
        assert kwargs["check"] is True
        return subprocess.CompletedProcess(args, 0, '"machine\\operator","S-1-5-21-123-456"\n')

    monkeypatch.setattr(subprocess, "run", run)
    assert local_operator.local_principal() == "windows-sid:S-1-5-21-123-456"


@pytest.mark.parametrize("output", ["", '"operator","arbitrary"', '"op","S-1-5-1"\n"op","S-1-5-2"'])
def test_windows_unverifiable_identity_refused(
    output: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_operator, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess([], 0, output),
    )
    with pytest.raises(ValueError):
        local_operator.local_principal()


def test_posix_uses_effective_uid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_operator, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(local_operator, "os", SimpleNamespace(name="posix", geteuid=lambda: 1017))
    assert local_operator.local_principal() == "posix-uid:1017"


def test_actual_local_identity_is_available() -> None:
    assert local_operator.local_principal().startswith(("windows-sid:S-1-", "posix-uid:"))
