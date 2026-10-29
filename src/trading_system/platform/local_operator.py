"""Capture the effective local OS identity; caller text is never authentication.

This identifies the process account only. It does not prove a human acted or
grant any approval privilege. Deployment remains under local OS account control.
"""

import csv
import ctypes
import io
import os
import re
import subprocess
from pathlib import Path


def local_principal() -> str:
    if os.name == "nt":
        directory = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetSystemDirectoryW(directory, len(directory))
        if not 0 < length < len(directory):
            raise ValueError("Windows system identity command unavailable")
        result = subprocess.run(
            [str(Path(directory.value) / "whoami.exe"), "/user", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        rows = list(csv.reader(io.StringIO(result.stdout)))
        if len(rows) != 1 or len(rows[0]) != 2 or not re.fullmatch(r"S-1-\d+(-\d+)+", rows[0][1]):
            raise ValueError("Unverifiable Windows local identity")
        return "windows-sid:" + rows[0][1]
    if os.name == "posix":
        return "posix-uid:" + str(os.geteuid())  # type: ignore[attr-defined]
    raise ValueError("Unsupported local identity platform")
