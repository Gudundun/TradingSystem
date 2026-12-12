"""Fail-closed Windows validation of provisioned T18 release TLS credentials.

The parent-owned release controller calls :func:`validate_release_credentials`
before it builds its dedicated TLS connection to the maintenance database. The
check consumes metadata only: canonical paths, Windows ownership and DACLs. It
never reads certificate or private-key bytes, never creates a certificate,
never grants a capability, never writes a file and never opens a database or
network connection.

The layout is fixed and derived solely from the explicitly admitted resource
directory::

    <admitted resource directory>/release-credentials/ca.crt
    <admitted resource directory>/release-credentials/client.crt
    <admitted resource directory>/release-credentials/client.key

No environment variable, user profile, working directory or other implicit
location is consulted. Both the admitted directory and the recorded owner SID
must be supplied by the controller.

Use hold_release_credentials for the TLS connection. It keeps Windows handles
open across inspection and connection so the admitted paths cannot be renamed
or written through ordinary Windows file operations. The T18 v2 single-user
model still trusts code running under the recorded Windows SID.
"""

import base64
import ctypes
import json
import os
import re
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Literal

from trading_system.platform.maintenance_contracts import absolute_path
from trading_system.platform.maintenance_io import _checked_root

CREDENTIAL_DIRECTORY = "release-credentials"
CA_FILENAME = "ca.crt"
CERTIFICATE_FILENAME = "client.crt"
PRIVATE_KEY_FILENAME = "client.key"
SYSTEM_SID = "S-1-5-18"

PathKind = Literal["directory", "file", "missing", "other"]

_SID_PATTERN = re.compile(r"^S-1-(?:[0-9]+-)+[0-9]+$", re.IGNORECASE)

_ACL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
# Load built-in modules only from this Windows PowerShell installation.
$env:PSModulePath = Join-Path $PSHOME 'Modules'
$allow = [System.Security.AccessControl.AceType]::AccessAllowed
$deny = [System.Security.AccessControl.AceType]::AccessDenied
$inherited = [System.Security.AccessControl.AceFlags]::Inherited
$json = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__PATHS__'))
$paths = ConvertFrom-Json $json
$records = foreach ($path in $paths) {
    $acl = Get-Acl -LiteralPath $path
    $descriptor = [System.Security.AccessControl.RawSecurityDescriptor]::new(
        $acl.GetSecurityDescriptorBinaryForm(), 0)
    if ($null -eq $descriptor.Owner -or $null -eq $descriptor.DiscretionaryAcl) {
        throw 'Release credential ACL is unavailable'
    }
    $owner = $descriptor.Owner.Value
    $entries = @(foreach ($ace in $descriptor.DiscretionaryAcl) {
        if ($ace.AceType -ne $allow -and $ace.AceType -ne $deny) {
            throw 'Release credential ACL contains an unsupported access entry'
        }
        [pscustomobject]@{
            sid = $ace.SecurityIdentifier.Value
            allow = ($ace.AceType -eq $allow)
            inherited = $ace.AceFlags.HasFlag($inherited)
        }
    })
    [pscustomobject]@{ owner = $owner; entries = $entries }
}
ConvertTo-Json -InputObject @($records) -Depth 4 -Compress
"""


@dataclass(frozen=True)
class AclEntry:
    """One observed Windows DACL entry; its rights are deliberately not interpreted."""

    sid: str
    allow: bool
    inherited: bool


@dataclass(frozen=True)
class PathObservation:
    """Read-only facts about one path; no file content is represented."""

    canonical_path: str | None
    kind: PathKind
    reparse: bool
    link_count: int
    owner_sid: str | None
    dacl: tuple[AclEntry, ...]


@dataclass(frozen=True)
class ReleaseCredentials:
    """Validated fixed paths for the controller's dedicated TLS connection."""

    directory: PureWindowsPath
    ca_file: PureWindowsPath
    certificate_file: PureWindowsPath
    private_key_file: PureWindowsPath
    owner_sid: str


Observer = Callable[[tuple[PureWindowsPath, ...]], Mapping[str, PathObservation]]


def _sid(value: object, field: str) -> str:
    if not isinstance(value, str) or _SID_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{field} must be a Windows security identifier")
    return value.upper()


def _expected_owner(value: object) -> str:
    sid = _sid(value, "expected_owner_sid")
    if sid == SYSTEM_SID:
        raise ValueError("expected_owner_sid must be the recorded user SID, not SYSTEM")
    return sid


def _root_path(value: str | os.PathLike[str]) -> PureWindowsPath:
    try:
        text = os.fspath(value)
    except TypeError:
        raise ValueError("admitted_root must be a filesystem path") from None
    if not isinstance(text, str):
        raise ValueError("admitted_root must be a text filesystem path")
    if any(ord(character) < 0x20 or ord(character) == 0x7F for character in text):
        raise ValueError("admitted_root must not contain control characters")
    root = PureWindowsPath(absolute_path(text))
    if not re.fullmatch(r"[A-Za-z]:", root.drive) or not root.is_absolute():
        raise ValueError("admitted_root must be an absolute local Windows path")
    if any(":" in part for part in root.parts[1:]) or "." in text.replace("\\", "/").split("/"):
        raise ValueError("admitted_root must be canonical and contain no alternate data stream")
    if root.parent == root:
        raise ValueError("admitted_root must be a dedicated directory, not a drive root")
    return root


def _observation(
    observations: Mapping[str, PathObservation], path: PureWindowsPath
) -> PathObservation:
    try:
        return observations[str(path)]
    except KeyError:
        raise ValueError(f"Release credential observation is missing for {path.name}") from None


def _require_directory(label: str, path: PureWindowsPath, observation: PathObservation) -> None:
    if observation.kind != "directory":
        raise ValueError(f"{label} is not an existing directory")
    if observation.reparse:
        raise ValueError(f"{label} must not be a reparse point")
    if observation.canonical_path is None or PureWindowsPath(observation.canonical_path) != path:
        raise ValueError(f"{label} must be its own canonical absolute path")


def _require_file(label: str, path: PureWindowsPath, observation: PathObservation) -> None:
    if observation.kind != "file":
        raise ValueError(f"{label} is not an existing regular file")
    if observation.reparse:
        raise ValueError(f"{label} must not be a reparse point")
    if observation.link_count != 1:
        raise ValueError(f"{label} must not be a hard link")
    if observation.canonical_path is None or PureWindowsPath(observation.canonical_path) != path:
        raise ValueError(f"{label} must be its own canonical absolute path")


def _require_private_acl(label: str, expected: str, observation: PathObservation) -> None:
    if observation.owner_sid is None:
        raise ValueError(f"{label} owner is unavailable")
    owner = _sid(observation.owner_sid, f"{label} owner")
    if owner != expected:
        raise ValueError(f"{label} owner is not the recorded Windows SID")
    if not observation.dacl:
        raise ValueError(f"{label} has no restrictive DACL")
    allowed = {expected, SYSTEM_SID}
    for entry in observation.dacl:
        sid = _sid(entry.sid, f"{label} DACL principal")
        if not entry.allow:
            raise ValueError(f"{label} DACL contains an explicit deny")
        if sid not in allowed:
            raise ValueError(
                f"{label} DACL names a principal other than the recorded SID and SYSTEM"
            )
    if not any(
        _sid(entry.sid, f"{label} DACL principal") == expected for entry in observation.dacl
    ):
        raise ValueError(f"{label} DACL does not grant the recorded SID")


def validate_release_credentials(
    admitted_root: str | os.PathLike[str],
    *,
    expected_owner_sid: str,
    observer: Observer | None = None,
) -> ReleaseCredentials:
    """Validate one already-provisioned credential directory before TLS use.

    ``admitted_root`` must be the exact canonical local resource directory and
    ``expected_owner_sid`` the actual SID recorded by the controller. The
    result contains only paths; the function grants no permission and reads no
    certificate or key material.
    """
    root = _root_path(admitted_root)
    expected = _expected_owner(expected_owner_sid)
    directory = root / CREDENTIAL_DIRECTORY
    ca_file = directory / CA_FILENAME
    certificate_file = directory / CERTIFICATE_FILENAME
    private_key_file = directory / PRIVATE_KEY_FILENAME
    paths = (root, directory, ca_file, certificate_file, private_key_file)
    if observer is None:
        if sys.platform != "win32" or ctypes.windll.kernel32.GetDriveTypeW(str(root.anchor)) != 3:
            raise ValueError("Release credential validation requires a fixed local Windows drive")
        _checked_root(Path(root))
        _checked_root(Path(directory))
        observations = observe_windows_paths(paths)
    else:
        observations = observer(paths)

    root_observation = _observation(observations, root)
    directory_observation = _observation(observations, directory)
    ca_observation = _observation(observations, ca_file)
    certificate_observation = _observation(observations, certificate_file)
    private_key_observation = _observation(observations, private_key_file)

    _require_directory("admitted resource directory", root, root_observation)
    _require_directory("release credential directory", directory, directory_observation)
    _require_file("CA certificate", ca_file, ca_observation)
    _require_file("client certificate", certificate_file, certificate_observation)
    _require_file("private key", private_key_file, private_key_observation)
    _require_private_acl("release credential directory", expected, directory_observation)
    _require_private_acl("CA certificate", expected, ca_observation)
    _require_private_acl("client certificate", expected, certificate_observation)
    _require_private_acl("private key", expected, private_key_observation)

    return ReleaseCredentials(
        directory=directory,
        ca_file=ca_file,
        certificate_file=certificate_file,
        private_key_file=private_key_file,
        owner_sid=expected,
    )


@contextmanager
def _hold_windows_path(path: Path, *, directory: bool) -> Iterator[None]:
    """Hold name stability on a directory or read stability on a regular file."""
    if sys.platform != "win32":
        raise ValueError("Release credential path cannot be held for TLS outside Windows")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    list_directory, generic_read = 1, 0x80000000
    share_read, share_write = 1, 2
    open_existing = 3
    open_reparse_point, backup_semantics = 0x00200000, 0x02000000
    handle = create(
        str(path),
        list_directory if directory else generic_read,
        share_read | share_write if directory else share_read,
        None,
        open_existing,
        open_reparse_point | (backup_semantics if directory else 0),
        None,
    )
    if handle == ctypes.c_void_p(-1).value:
        raise ValueError("Release credential path cannot be held for TLS") from ctypes.WinError()
    try:
        yield
    finally:
        close(handle)


@contextmanager
def hold_release_credentials(
    admitted_root: str | os.PathLike[str], *, expected_owner_sid: str
) -> Iterator[ReleaseCredentials]:
    """Validate and hold the credential paths until the caller finishes using them."""
    root = _root_path(admitted_root)
    owner = _expected_owner(expected_owner_sid)
    if sys.platform != "win32" or ctypes.windll.kernel32.GetDriveTypeW(root.anchor) != 3:
        raise ValueError("Release credential validation requires a fixed local Windows drive")
    directory = Path(root / CREDENTIAL_DIRECTORY)
    with ExitStack() as stack:
        # Open ancestors first so a checked parent cannot change names while
        # opening its child. Also keep files stable during libpq's own opens.
        for parent in (*reversed(directory.parents), directory):
            stack.enter_context(_hold_windows_path(parent, directory=True))
            _checked_root(parent)
        for name in (CA_FILENAME, CERTIFICATE_FILENAME, PRIVATE_KEY_FILENAME):
            stack.enter_context(_hold_windows_path(directory / name, directory=False))
        yield validate_release_credentials(root, expected_owner_sid=owner)


@dataclass(frozen=True)
class _StatFacts:
    kind: PathKind
    canonical_path: str | None
    reparse: bool
    link_count: int
    identity: tuple[int, int] | None = None


def _kind(info: os.stat_result) -> PathKind:
    if stat.S_ISDIR(info.st_mode):
        return "directory"
    if stat.S_ISREG(info.st_mode):
        return "file"
    return "other"


def _stat_facts(path: PureWindowsPath) -> _StatFacts:
    native = Path(str(path))
    try:
        link = native.lstat()
    except FileNotFoundError:
        return _StatFacts(kind="missing", canonical_path=None, reparse=False, link_count=0)
    except OSError as error:
        raise ValueError("Release credential path cannot be observed") from error
    reparse = stat.S_ISLNK(link.st_mode) or bool(
        getattr(link, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )
    if reparse:
        return _StatFacts(kind=_kind(link), canonical_path=None, reparse=True, link_count=0)
    try:
        canonical = str(native.resolve(strict=True))
        opened = native.stat()
    except (OSError, RuntimeError) as error:
        raise ValueError("Release credential canonical path cannot be observed") from error
    if opened.st_ino == 0 or not os.path.samestat(link, opened):
        raise ValueError("Release credential path identity changed or is unavailable")
    return _StatFacts(
        kind=_kind(opened),
        canonical_path=canonical,
        reparse=False,
        link_count=opened.st_nlink,
        identity=(opened.st_dev, opened.st_ino),
    )


def _acl_command(paths: tuple[PureWindowsPath, ...]) -> str:
    payload = json.dumps([str(path) for path in paths], ensure_ascii=True)
    encoded = base64.b64encode(payload.encode("utf-8")).decode("ascii")
    return _ACL_SCRIPT.replace("__PATHS__", encoded)


def _parse_acl_records(stdout: str, expected: int) -> list[tuple[str, tuple[AclEntry, ...]]]:
    try:
        parsed: object = json.loads(stdout)
    except json.JSONDecodeError:
        raise ValueError("Release credential ACL observation is not valid JSON") from None
    if not isinstance(parsed, list) or len(parsed) != expected:
        raise ValueError("Release credential ACL observation has the wrong shape")
    records: list[tuple[str, tuple[AclEntry, ...]]] = []
    for record in parsed:
        if not isinstance(record, dict) or set(record) != {"owner", "entries"}:
            raise ValueError("Release credential ACL record has the wrong shape")
        owner = _sid(record["owner"], "observed owner")
        raw_entries = record["entries"]
        if not isinstance(raw_entries, list):
            raise ValueError("Release credential DACL observation has the wrong shape")
        entries: list[AclEntry] = []
        for raw in raw_entries:
            if not isinstance(raw, dict) or set(raw) != {"sid", "allow", "inherited"}:
                raise ValueError("Release credential DACL entry has the wrong shape")
            allow, inherited = raw["allow"], raw["inherited"]
            if type(allow) is not bool or type(inherited) is not bool:
                raise ValueError("Release credential DACL flags are not booleans")
            entries.append(
                AclEntry(
                    sid=_sid(raw["sid"], "DACL principal"),
                    allow=allow,
                    inherited=inherited,
                )
            )
        records.append((owner, tuple(entries)))
    return records


def _windows_powershell() -> Path:
    if sys.platform != "win32":
        raise ValueError("Windows system directory cannot be observed outside Windows")
    buffer = ctypes.create_unicode_buffer(32768)
    size = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    if not 0 < size < len(buffer):
        raise ValueError("Windows system directory cannot be observed")
    return Path(buffer.value) / "WindowsPowerShell" / "v1.0" / "powershell.exe"


def _observe_acls(
    paths: tuple[PureWindowsPath, ...],
) -> dict[PureWindowsPath, tuple[str, tuple[AclEntry, ...]]]:
    if not paths:
        return {}
    try:
        completed = subprocess.run(
            [
                str(_windows_powershell()),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                _acl_command(paths),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except OSError, subprocess.SubprocessError:
        raise ValueError("Release credential ACL observation is unavailable") from None
    records = _parse_acl_records(completed.stdout, len(paths))
    return dict(zip(paths, records, strict=True))


def observe_windows_paths(
    paths: tuple[PureWindowsPath, ...],
) -> Mapping[str, PathObservation]:
    """Observe canonical paths and ACL metadata read-only on Windows.

    Only the local filesystem is touched: ``lstat``/``stat``/``resolve`` and
    PowerShell ``Get-Acl``. No file content, database or network is accessed.
    The stat facts are compared before and after the ACL call so a path that
    changes during observation is rejected. This is still a point-in-time
    check, not a handle-bound guarantee against a same-SID attacker.
    """
    if os.name != "nt":
        raise ValueError("Release credential validation requires Windows")
    if not paths or not all(isinstance(path, PureWindowsPath) for path in paths):
        raise ValueError("Release credential observation requires explicit Windows paths")
    if len(set(paths)) != len(paths):
        raise ValueError("Release credential paths must be unique")

    before = {str(path): _stat_facts(path) for path in paths}
    acl_targets = tuple(
        path
        for path in paths
        if before[str(path)].kind in {"directory", "file"} and not before[str(path)].reparse
    )
    acls = _observe_acls(acl_targets)
    observations: dict[str, PathObservation] = {}
    for path in paths:
        facts = before[str(path)]
        observed = acls.get(path)
        owner, entries = observed if observed is not None else (None, ())
        observations[str(path)] = PathObservation(
            canonical_path=facts.canonical_path,
            kind=facts.kind,
            reparse=facts.reparse,
            link_count=facts.link_count,
            owner_sid=owner,
            dacl=entries,
        )
    if {str(path): _stat_facts(path) for path in paths} != before:
        raise ValueError("Release credential paths changed during observation")
    return observations
