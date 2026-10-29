"""Approval Owner display receipts. Output completion is distinct from human action."""

import hashlib
import json
from collections.abc import Callable
from datetime import UTC
from typing import Any
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.approval.contracts import PlanReader
from trading_system.approval.presentation import build_display, verify_display
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.platform.local_operator import local_principal
from trading_system.platform.secrets import SecretRedactor


def encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


class DisplayStore:
    def __init__(
        self,
        engine: Engine,
        cas: LocalCAS,
        environment: str,
        plans: PlanReader,
        redactor: SecretRedactor,
    ) -> None:
        if environment != "TEST":
            raise ValueError("Approval display supports SYNTHETIC TEST only")
        with engine.connect() as c:
            if tuple(c.execute(text("SELECT current_database(),current_user")).one()) != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Approval database identity mismatch")
        self.engine, self.cas, self.plans, self.redactor = engine, cas, plans, redactor

    def display(self, ref: dict[str, Any], emit: Callable[[str], None]) -> dict[str, Any]:
        """Emit/flush first, then record exact bytes. A failed emit creates no receipt.

        The receipt proves transport completion only, not perception, consent,
        privilege or a human decision. A DB failure after output is safe to retry
        as a fresh display; an unrecorded output never authorizes anything.
        """
        principal = local_principal()
        with self.engine.begin() as c:
            value = self.plans.approval_input(c, ref)
            if value["environment"] != "TEST" or value["portfolio_mode"] != "SHADOW":
                raise ValueError("Synthetic TEST SHADOW required")
            manifest = build_display(value["plan"])
            raw = encoded(manifest)
            if self.redactor.redact(raw.decode()) != raw.decode():
                raise ValueError("Secret material refused in display")
            identity = str(uuid4())
            # Persist CAS before emitting. No DB receipt points to a future display.
            key = self.cas.put_bytes(raw)
            emit(manifest["text"])
            now = c.scalar(text("SELECT clock_timestamp()"))
            c.execute(
                text("""INSERT INTO approval.displays
                VALUES (:id,:plan,:version,:ph,:dh,:key,:ch,:principal,:now,
                'CLI_STDOUT_FLUSHED')"""),
                {
                    "id": identity,
                    "plan": ref["object_id"],
                    "version": int(ref["version"]),
                    "ph": manifest["plan_hash"],
                    "dh": manifest["display_hash"],
                    "key": key,
                    "ch": hashlib.sha256(raw).hexdigest(),
                    "principal": principal,
                    "now": now,
                },
            )
        return self.read(identity)

    def read(self, identity: str) -> dict[str, Any]:
        with self.engine.begin() as c:
            return self.read_in(c, identity)

    def read_in(self, c: Connection, identity: str) -> dict[str, Any]:
        row = (
            c.execute(text("SELECT * FROM approval.displays WHERE id=:id"), {"id": identity})
            .mappings()
            .one()
        )
        raw = self.cas.read(row["content_key"])
        manifest = json.loads(raw)
        ref = {"object_id": row["plan_id"], "version": str(row["plan_version"])}
        plan = self.plans.approval_input(c, ref, historical=True)["plan"]
        verify_display(plan, manifest)
        if (
            hashlib.sha256(raw).hexdigest() != row["content_hash"]
            or manifest["plan_hash"] != row["plan_hash"]
            or manifest["display_hash"] != row["display_hash"]
        ):
            raise IntegrityError("Display receipt mismatch")
        return {
            "display_ref": {"object_id": identity, "version": "1"},
            "plan_ref": ref,
            "manifest": manifest,
            "local_principal": row["local_principal"],
            "emitted_at": row["emitted_at"].astimezone(UTC).isoformat(),
            "transport": row["transport"],
            "human_perception": "UNKNOWN",
            "approval_authority": False,
        }
