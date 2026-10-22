import os
import re
from typing import Protocol

from pydantic import SecretStr


class SecretProvider(Protocol):
    def get(self, name: str) -> SecretStr: ...


class EnvironmentSecrets:
    def get(self, name: str) -> SecretStr:
        value = os.environ.get(name)
        if not value:
            raise ValueError("Required secret is absent")
        return SecretStr(value)


class SecretRedactor:
    def __init__(self, secrets: tuple[SecretStr, ...] = ()) -> None:
        self._values = tuple(s.get_secret_value() for s in secrets if s.get_secret_value())

    def redact(self, value: object) -> object:
        if isinstance(value, SecretStr):
            return "[REDACTED]"
        if isinstance(value, dict):
            return {
                str(self.redact(str(k))): "[REDACTED]"
                if any(x in str(k).lower() for x in ("password", "secret", "token", "credential"))
                else self.redact(v)
                for k, v in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self.redact(v) for v in value]
        if isinstance(value, str):
            for secret in self._values:
                value = value.replace(secret, "[REDACTED]")
            return re.sub(r"(\w+://)[^\s/@]+:[^\s/@]+@", r"\1[REDACTED]@", value)
        return value
