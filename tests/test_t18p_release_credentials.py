"""Pure validation checks for the fixed Windows release credential layout."""

import base64
import inspect
import json
from collections.abc import Callable
from pathlib import PureWindowsPath
from typing import cast

import pytest

from trading_system.platform import maintenance_release_credentials as credentials
from trading_system.platform.maintenance_release_credentials import (
    AclEntry,
    PathObservation,
    ReleaseCredentials,
    validate_release_credentials,
)

ROOT = PureWindowsPath("D:/t18-resource")
DIRECTORY = ROOT / "release-credentials"
CA = DIRECTORY / "ca.crt"
CERTIFICATE = DIRECTORY / "client.crt"
PRIVATE_KEY = DIRECTORY / "client.key"
SID = "S-1-5-21-111-222-333-1001"
OTHER_SID = "S-1-5-21-111-222-333-1002"
SYSTEM = "S-1-5-18"


def _observation(
    path: PureWindowsPath,
    *,
    kind: credentials.PathKind = "file",
    canonical: str | None = None,
    reparse: bool = False,
    link_count: int = 1,
    owner: str | None = SID,
    dacl: tuple[AclEntry, ...] | None = None,
) -> PathObservation:
    if kind == "missing":
        return PathObservation(None, "missing", False, 0, None, ())
    return PathObservation(
        canonical_path=str(path) if canonical is None else canonical,
        kind=kind,
        reparse=reparse,
        link_count=link_count,
        owner_sid=owner,
        dacl=(AclEntry(SID, True, False),) if dacl is None else dacl,
    )


def _clean(
    *,
    root: PathObservation | None = None,
    directory: PathObservation | None = None,
    ca: PathObservation | None = None,
    certificate: PathObservation | None = None,
    private_key: PathObservation | None = None,
) -> dict[str, PathObservation]:
    return {
        str(ROOT): root or _observation(ROOT, kind="directory"),
        str(DIRECTORY): directory or _observation(DIRECTORY, kind="directory"),
        str(CA): ca or _observation(CA),
        str(CERTIFICATE): certificate or _observation(CERTIFICATE),
        str(PRIVATE_KEY): private_key or _observation(PRIVATE_KEY),
    }


class Observer:
    def __init__(self, values: dict[str, PathObservation]) -> None:
        self.values = values
        self.seen: tuple[PureWindowsPath, ...] | None = None

    def __call__(self, paths: tuple[PureWindowsPath, ...]) -> dict[str, PathObservation]:
        self.seen = paths
        return self.values


def _validate(
    values: dict[str, PathObservation], *, root: str = str(ROOT), owner: object = SID
) -> ReleaseCredentials:
    return validate_release_credentials(
        root, expected_owner_sid=cast(str, owner), observer=Observer(values)
    )


def test_fixed_layout_is_derived_only_from_the_admitted_root() -> None:
    observer = Observer(_clean())

    result = validate_release_credentials(
        str(ROOT), expected_owner_sid=SID.lower(), observer=observer
    )

    assert result == ReleaseCredentials(DIRECTORY, CA, CERTIFICATE, PRIVATE_KEY, SID)
    assert observer.seen == (ROOT, DIRECTORY, CA, CERTIFICATE, PRIVATE_KEY)


@pytest.mark.parametrize(
    "root",
    [
        "relative\\t18-resource",
        "D:/x/../y",
        "D:/x/./y",
        "D:/t18-resource:stream",
        "\\\\server\\share\\t18-resource",
        "D:/",
        "/tmp/t18-resource",
        "",
    ],
)
def test_admitted_root_must_be_an_absolute_local_directory(root: str) -> None:
    observer = Observer(_clean())

    with pytest.raises(ValueError):
        validate_release_credentials(root, expected_owner_sid=SID, observer=observer)

    assert observer.seen is None


@pytest.mark.parametrize("value", [123, None, b"D:/t18-resource", object()])
def test_admitted_root_must_be_a_text_path(value: object) -> None:
    observer = Observer(_clean())

    with pytest.raises(ValueError, match="filesystem path"):
        validate_release_credentials(cast(str, value), expected_owner_sid=SID, observer=observer)

    assert observer.seen is None


def test_admitted_root_control_characters_are_rejected() -> None:
    with pytest.raises(ValueError, match="control characters"):
        validate_release_credentials(
            "D:/t18\x00resource", expected_owner_sid=SID, observer=Observer(_clean())
        )


@pytest.mark.parametrize(
    "observation",
    [
        _observation(ROOT, kind="missing"),
        _observation(ROOT, kind="file"),
        _observation(ROOT, kind="other"),
        _observation(ROOT, kind="directory", reparse=True, canonical=None),
        _observation(ROOT, kind="directory", canonical="D:/somewhere-else"),
    ],
)
def test_admitted_root_must_be_a_canonical_ordinary_directory(
    observation: PathObservation,
) -> None:
    with pytest.raises(ValueError, match="admitted resource directory"):
        _validate(_clean(root=observation))


@pytest.mark.parametrize(
    "observation",
    [
        _observation(DIRECTORY, kind="missing"),
        _observation(DIRECTORY, kind="file"),
        _observation(DIRECTORY, kind="other"),
        _observation(DIRECTORY, kind="directory", reparse=True, canonical=None),
        _observation(DIRECTORY, kind="directory", canonical="D:/other-credentials"),
    ],
)
def test_credential_directory_must_be_canonical_and_not_a_link(
    observation: PathObservation,
) -> None:
    with pytest.raises(ValueError, match="release credential directory"):
        _validate(_clean(directory=observation))


@pytest.mark.parametrize(
    ("filename", "attribute"),
    [
        (CA, "ca"),
        (CERTIFICATE, "certificate"),
        (PRIVATE_KEY, "private_key"),
    ],
)
@pytest.mark.parametrize(
    "observation",
    [
        lambda path: _observation(path, kind="missing"),
        lambda path: _observation(path, kind="directory"),
        lambda path: _observation(path, kind="other"),
        lambda path: _observation(path, reparse=True, canonical=None),
        lambda path: _observation(path, link_count=2),
        lambda path: _observation(path, canonical="D:/elsewhere.crt"),
    ],
    ids=["missing", "directory", "other", "reparse", "hardlink", "noncanonical"],
)
def test_each_fixed_file_must_be_a_single_canonical_ordinary_file(
    filename: PureWindowsPath,
    attribute: str,
    observation: Callable[[PureWindowsPath], PathObservation],
) -> None:
    values = _clean(**{attribute: observation(filename)})

    with pytest.raises(ValueError):
        _validate(values)


@pytest.mark.parametrize("owner", ["", "S-1", "not-a-sid", "S-1-5-18-", None, 1])
def test_expected_sid_must_be_a_well_formed_identifier(owner: object) -> None:
    with pytest.raises(ValueError, match="expected_owner_sid"):
        _validate(_clean(), owner=owner)


def test_system_cannot_be_the_recorded_operator_identity() -> None:
    with pytest.raises(ValueError, match="not SYSTEM"):
        _validate(_clean(), owner=SYSTEM)


@pytest.mark.parametrize("attribute", ["directory", "private_key"])
def test_directory_and_private_key_owner_must_match_the_recorded_sid(attribute: str) -> None:
    values = _clean(
        **{
            attribute: (
                _observation(DIRECTORY, kind="directory", owner=OTHER_SID)
                if attribute == "directory"
                else _observation(PRIVATE_KEY, owner=OTHER_SID)
            )
        }
    )

    with pytest.raises(ValueError, match="owner is not the recorded Windows SID"):
        _validate(values)


def test_private_key_owner_is_checked_independently() -> None:
    values = _clean(private_key=_observation(PRIVATE_KEY, owner=OTHER_SID))

    with pytest.raises(ValueError, match="private key owner"):
        _validate(values)


@pytest.mark.parametrize(
    "dacl",
    [
        (),
        (AclEntry(OTHER_SID, True, False),),
        (AclEntry(OTHER_SID, True, True),),
        (AclEntry(SID, False, False),),
        (AclEntry(SID, True, False), AclEntry(SYSTEM, False, False)),
        (AclEntry(SYSTEM, True, False),),
    ],
    ids=["empty", "foreign", "inherited-foreign", "deny", "deny-system", "system-only"],
)
@pytest.mark.parametrize("attribute", ["directory", "private_key"])
def test_dacl_must_name_only_the_recorded_sid_and_system(
    attribute: str, dacl: tuple[AclEntry, ...]
) -> None:
    values = _clean(
        **{
            attribute: (
                _observation(DIRECTORY, kind="directory", dacl=dacl)
                if attribute == "directory"
                else _observation(PRIVATE_KEY, dacl=dacl)
            )
        }
    )

    with pytest.raises(ValueError, match="DACL|restrictive"):
        _validate(values)


@pytest.mark.parametrize("attribute", ["directory", "private_key"])
def test_system_ace_beside_the_recorded_sid_is_allowed(attribute: str) -> None:
    dacl = (AclEntry(SID, True, False), AclEntry(SYSTEM, True, True))
    values = _clean(
        **{
            attribute: (
                _observation(DIRECTORY, kind="directory", dacl=dacl)
                if attribute == "directory"
                else _observation(PRIVATE_KEY, dacl=dacl)
            )
        }
    )

    assert _validate(values).owner_sid == SID


@pytest.mark.parametrize(("member", "path"), [("ca", CA), ("certificate", CERTIFICATE)])
def test_rejects_a_foreign_ace_on_either_certificate(member: str, path: PureWindowsPath) -> None:
    values = _clean(**{member: _observation(path, dacl=(AclEntry(OTHER_SID, True, False),))})
    with pytest.raises(ValueError, match="certificate DACL"):
        _validate(values)


def test_observation_rejects_same_name_replacement(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace
    from types import SimpleNamespace

    first = credentials._StatFacts("file", str(PRIVATE_KEY), False, 1, (1, 20))
    second = replace(first, identity=(1, 21))
    observations = iter((first, second))
    monkeypatch.setattr(credentials, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(credentials, "_stat_facts", lambda _: next(observations))
    monkeypatch.setattr(credentials, "_observe_acls", lambda _: {})
    with pytest.raises(ValueError, match="paths changed"):
        credentials.observe_windows_paths((PRIVATE_KEY,))


def test_missing_observation_is_rejected() -> None:
    values = _clean()
    del values[str(PRIVATE_KEY)]

    with pytest.raises(ValueError, match="observation is missing"):
        _validate(values)


def test_acl_parser_reads_the_owner_and_entries() -> None:
    output = json.dumps(
        [
            {
                "owner": SID.lower(),
                "entries": [
                    {"sid": SYSTEM, "allow": True, "inherited": True},
                    {"sid": SID, "allow": True, "inherited": False},
                ],
            }
        ]
    )

    assert credentials._parse_acl_records(output, 1) == [
        (
            SID,
            (
                AclEntry(SYSTEM, True, True),
                AclEntry(SID, True, False),
            ),
        )
    ]


@pytest.mark.parametrize(
    ("output", "count"),
    [
        ("not json", 1),
        ("{}", 1),
        ("[]", 1),
        ('[{"owner": "' + SID + '"}]', 1),
        ('[{"owner": "' + SID + '", "entries": [], "extra": 1}]', 1),
        ('[{"owner": "' + SID + '", "entries": {}}]', 1),
        ('[{"owner": "not-a-sid", "entries": []}]', 1),
        ('[{"owner": "' + SID + '", "entries": [{"sid": "' + SID + '"}]}]', 1),
        (
            '[{"owner": "'
            + SID
            + '", "entries": [{"sid": "'
            + SID
            + '", "allow": 1, "inherited": false}]}]',
            1,
        ),
        (
            '[{"owner": "'
            + SID
            + '", "entries": [{"sid": "not-a-sid", "allow": true, "inherited": false}]}]',
            1,
        ),
        ('[{"owner": "' + SID + '", "entries": []}]', 2),
    ],
)
def test_acl_parser_fails_closed_on_any_shape_deviation(output: str, count: int) -> None:
    with pytest.raises(ValueError, match="Release credential ACL|observed owner|DACL"):
        credentials._parse_acl_records(output, count)


def test_acl_command_is_read_only_and_embeds_only_the_requested_paths() -> None:
    command = credentials._acl_command((ROOT, PRIVATE_KEY))

    assert "Get-Acl" in command
    assert "$env:PSModulePath = Join-Path $PSHOME 'Modules'" in command
    for forbidden in (
        "Set-Acl",
        "New-SelfSignedCertificate",
        "certutil",
        "icacls",
        "New-Item",
        "Remove-Item",
        "Set-Content",
    ):
        assert forbidden not in command
    encoded = command.split("FromBase64String('", 1)[1].split("')", 1)[0]
    assert json.loads(base64.b64decode(encoded).decode("utf-8")) == [
        str(ROOT),
        str(PRIVATE_KEY),
    ]


def test_module_has_no_environment_fallback_or_file_content_reads() -> None:
    source = inspect.getsource(credentials)

    for forbidden in (
        "os.environ",
        "getenv",
        "GetEnvironmentVariable",
        ".read_text(",
        ".read_bytes(",
        "open(",
        "CreateFile",
    ):
        assert forbidden not in source
    assert source.count("subprocess.run") == 1
    assert '"powershell.exe"' in source
