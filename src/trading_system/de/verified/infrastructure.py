"""D&E-owned T04 local capability. All Authority writes share T02's fenced transaction."""

import json
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.de.contracts import Submission
from trading_system.de.extraction import content_hash, extract_pdf
from trading_system.de.verified_contracts import (
    DEFINITION,
    ExactRef,
    Extract,
    Freeze,
    Verify,
    parse_command,
)
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.workflow.contracts import Claim, WorkflowConflict


def encoded(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def one(c: Connection, sql: str, **params: Any) -> dict[str, Any]:
    row = c.execute(text(sql), params).mappings().one_or_none()
    if row is None:
        raise ValueError("Exact D&E member not found")
    return dict(row)


class VerifiedCapability:
    definition = DEFINITION

    def __init__(self, cas: LocalCAS, environment: str) -> None:
        if environment not in {"DEV", "TEST"}:
            raise ValueError("T04 refuses PROD")
        self.cas, self.environment = cas, environment

    def _basis(self, key: str) -> None:
        if not self.cas.read(key).strip():
            raise IntegrityError("Empty usage/availability evidence")

    def _raw(self, c: Connection, ref: ExactRef) -> dict[str, Any]:
        raw = one(
            c,
            """SELECT e.*,a.storage_key FROM de.evidence e
                     JOIN de.raw_artifacts a ON e.sha256=a.sha256
                     WHERE e.id=:id AND e.version=:version""",
            id=ref.object_id,
            version=ref.version,
        )
        if raw["fixture"] and self.environment != "TEST":
            raise ValueError("Synthetic evidence is TEST-only")
        self.cas.verify(raw["storage_key"])
        lines = [
            dict(row)
            for row in c.execute(
                text("""SELECT * FROM de.lineage
                 WHERE evidence_id=:id AND request_id=:origin ORDER BY source_id"""),
                {"id": raw["id"], "origin": raw["origin_request_id"]},
            ).mappings()
        ]
        receipt = c.scalar(
            text("""SELECT p.id FROM de.publications p
                    JOIN de.results r ON p.result_id=r.id JOIN workflow.requests q
                    ON q.completion_id=p.completion_id WHERE q.id=:origin AND r.evidence_id=:id"""),
            {"origin": raw["origin_request_id"], "id": raw["id"]},
        )
        if not lines or receipt is None:
            raise IntegrityError("RAW origin publication/lineage missing")
        for line in lines:
            submission = Submission.model_validate(line["submission"])
            expected = next(
                (s for s in submission.sources if s.source_id == line["source_id"]), None
            )
            if (
                expected is None
                or expected.url != line["url"]
                or line["independence_group"] != raw["id"]
                or line["relation"]
                != ("PRIMARY_ARTIFACT" if expected.role == "PRIMARY" else "SAME_ARTIFACT_MIRROR")
            ):
                raise IntegrityError("RAW source relation conflict")
            self._basis(line["usage_basis_key"])
        if {line["source_id"] for line in lines} != {s.source_id for s in submission.sources}:
            raise IntegrityError("RAW origin sources incomplete")
        raw["lineage"] = json.loads(encoded(lines))
        return raw

    def _candidate(self, c: Connection, candidate_id: str) -> dict[str, Any]:
        row = one(c, "SELECT * FROM de.extraction_candidates WHERE id=:id", id=candidate_id)
        payload = row["content"]
        if content_hash(payload) != row["content_hash"]:
            raise IntegrityError("Candidate hash mismatch")
        raw = self._raw(c, ExactRef.model_validate(payload["raw_ref"]))
        extraction = payload["extraction"]
        if extraction["extractor"] == "byd-text-pdf@2":
            if (
                extract_pdf(self.cas.read(raw["storage_key"]), version="byd-text-pdf@2")
                != extraction
            ):
                raise IntegrityError("Currency extraction does not match exact source bytes/spans")
        self._basis(payload["usage"]["basis_key"])
        return row

    def _structured(self, c: Connection, ref: ExactRef) -> dict[str, Any]:
        row = one(
            c,
            "SELECT * FROM de.structured_evidence WHERE id=:id AND version=:version",
            id=ref.object_id,
            version=int(ref.version),
        )
        candidate = self._candidate(c, row["candidate_id"])
        decision = one(
            c, "SELECT * FROM de.human_verifications WHERE id=:id", id=row["verification_id"]
        )
        if (
            decision["decision"] != "APPROVE"
            or decision["candidate_id"] != candidate["id"]
            or decision["candidate_hash"] != candidate["content_hash"]
            or candidate["validation"] != "PASS"
        ):
            raise IntegrityError("Structured verification binding invalid")
        key = decision["action"]["availability_basis_key"]
        if candidate["content"]["extraction"]["extractor"] == "byd-text-pdf@2":
            if row["content"]["facts"] != candidate["content"]:
                raise IntegrityError("Verified currency facts differ from approved candidate")
        if key is not None:
            self._basis(key)
        return row

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        c = cast(Connection, transaction)
        command = parse_command(inputs)
        if isinstance(command, Extract):
            self._raw(c, command.raw_ref)
            self._basis(command.usage.basis_key)
        elif isinstance(command, Verify):
            self._candidate(c, command.candidate_id)
            if command.availability_basis_key:
                self._basis(command.availability_basis_key)
        else:
            for ref in command.members:
                self._structured(c, ref)

    def publication(self, transaction: object, completion_id: str) -> str | None:
        value = cast(Connection, transaction).scalar(
            text("SELECT result_id FROM de.t04_publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        return str(value) if value is not None else None

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        old = self.publication(c, claim.completion_id)
        if old is not None:
            return old
        command = parse_command(inputs)
        # Acquire this action's ordinary INSERT table locks before stamping any
        # business availability. A maintenance/table-lock wait must not happen
        # later, after Structured Evidence has recorded an earlier timestamp.
        tables = ["de.t04_results", "de.t04_publications", "de.t04_outbox"]
        if isinstance(command, Extract):
            tables.append("de.extraction_candidates")
        elif isinstance(command, Verify):
            tables.extend(("de.human_verifications", "de.structured_evidence"))
        else:
            tables.append("de.research_contexts")
        # Identifiers above are fixed owner literals, never command input.
        # ROW EXCLUSIVE is compatible with other normal publishers; it does
        # not serialize them or introduce a second scheduling mechanism.
        c.execute(text("LOCK TABLE " + ",".join(sorted(tables)) + " IN ROW EXCLUSIVE MODE"))
        now = self._server_time(c)
        if isinstance(command, Extract):
            result = self._extract(c, command, claim, now)
        elif isinstance(command, Verify):
            result = self._verify(c, command, claim, now)
        else:
            result = self._freeze(c, command, now)
        # T02's dispatch time predates owner work/lock waits. Publication records
        # use current server time after that work, never the stale dispatch time.
        now = self._server_time(c)
        result_id, publication_id = str(uuid4()), str(uuid4())
        c.execute(
            text("""INSERT INTO de.t04_results(id,completion_id,content,created_at)
                  VALUES (:id,:completion,CAST(:content AS jsonb),:now)"""),
            {
                "id": result_id,
                "completion": claim.completion_id,
                "content": encoded(result),
                "now": now,
            },
        )
        c.execute(
            text("""INSERT INTO de.t04_publications
                  (id,completion_id,result_id,attempt_id,published_at)
                  VALUES (:id,:completion,:result,:attempt,:now)"""),
            {
                "id": publication_id,
                "completion": claim.completion_id,
                "result": result_id,
                "attempt": claim.attempt_id,
                "now": now,
            },
        )
        c.execute(
            text("INSERT INTO de.t04_outbox(id,result_id) VALUES (:id,:result)"),
            {"id": publication_id, "result": result_id},
        )
        if isinstance(command, Verify):
            # Later work may still consume the remaining business TTL. A
            # crossing rolls back the decision, evidence and publication.
            expired = c.scalar(
                text("""SELECT clock_timestamp() >= expires_at
                        FROM de.extraction_candidates WHERE id=:id"""),
                {"id": command.candidate_id},
            )
            if expired:
                raise ValueError("Candidate expired before publication completed")
        return result_id

    def _server_time(self, c: Connection) -> datetime:
        return cast(datetime, c.scalar(text("SELECT clock_timestamp()")))

    def _lock(self, c: Connection, raw_id: str) -> None:
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:id,0))"), {"id": raw_id})

    def _extract(self, c: Connection, cmd: Extract, claim: Claim, now: datetime) -> dict[str, Any]:
        raw = self._raw(c, cmd.raw_ref)
        self._lock(c, raw["id"])
        current = (
            c.execute(
                text("""SELECT id,version FROM de.extraction_candidates
                       WHERE raw_id=:raw ORDER BY version DESC LIMIT 1"""),
                {"raw": raw["id"]},
            )
            .mappings()
            .one_or_none()
        )
        if (current["id"] if current else None) != cmd.expected_candidate:
            raise WorkflowConflict("Candidate base is stale")
        if (cmd.usage.basis_kind == "SYNTHETIC_FIXTURE") != raw["fixture"]:
            raise ValueError("Parse usage/fixture mismatch")
        if cmd.usage.reviewed_at > now:
            raise ValueError("Future parse usage review")
        content = self.cas.read(raw["storage_key"])
        extraction = (
            extract_pdf(content)
            if cmd.extractor_version == "byd-text-pdf@1"
            else extract_pdf(content, version=cmd.extractor_version)
        )
        now = self._server_time(c)
        payload = {
            "raw_ref": cmd.raw_ref.model_dump(),
            "raw_sha256": raw["sha256"],
            "raw_published_time": raw["metadata"],
            "raw_ingested_at": str(raw["ingested_at"]),
            "sources": raw["lineage"],
            "independent_evidence_count": 1,
            "fixture": raw["fixture"],
            "usage": cmd.usage.model_dump(mode="json"),
            "extraction": extraction,
            "predecessor_candidate": cmd.expected_candidate,
        }
        candidate_id, digest = str(uuid4()), content_hash(payload)
        c.execute(
            text("""INSERT INTO de.extraction_candidates
                  (id,raw_id,version,content_hash,content,validation,created_at,expires_at,request_id)
                  VALUES (:id,:raw,:version,:hash,CAST(:content AS jsonb),
                          :validation,:now,:expires,:request)"""),
            {
                "id": candidate_id,
                "raw": raw["id"],
                "version": current["version"] + 1 if current else 1,
                "hash": digest,
                "content": encoded(payload),
                "validation": extraction["validation"],
                "now": now,
                "expires": now + timedelta(seconds=cmd.verification_ttl_seconds),
                "request": claim.request_id,
            },
        )
        return {
            "candidate_id": candidate_id,
            "candidate_hash": digest,
            "content": payload,
            "validation": extraction["validation"],
            "created_at": now,
            "expires_at": now + timedelta(seconds=cmd.verification_ttl_seconds),
        }

    def _verify(self, c: Connection, cmd: Verify, claim: Claim, now: datetime) -> dict[str, Any]:
        candidate = one(
            c, "SELECT raw_id FROM de.extraction_candidates WHERE id=:id", id=cmd.candidate_id
        )
        self._lock(c, candidate["raw_id"])
        candidate = self._candidate(c, cmd.candidate_id)
        payload = candidate["content"]
        if cmd.candidate_hash != candidate["content_hash"]:
            raise WorkflowConflict("Verification content hash conflict")
        if payload["fixture"] != (cmd.actor_kind == "SYNTHETIC_TEST"):
            raise ValueError(
                "Fixture verification must be synthetic; real verification must be HUMAN"
            )
        latest = c.scalar(
            text("SELECT max(version) FROM de.extraction_candidates WHERE raw_id=:id"),
            {"id": candidate["raw_id"]},
        )
        if candidate["version"] != latest:
            raise WorkflowConflict("Superseded candidate cannot be verified")
        if c.scalar(
            text("SELECT id FROM de.human_verifications WHERE candidate_id=:id"),
            {"id": candidate["id"]},
        ):
            raise WorkflowConflict("Candidate already decided; create a new candidate")
        identity = "structured:" + candidate["raw_id"]
        current = c.scalar(
            text("SELECT max(version) FROM de.structured_evidence WHERE id=:id"), {"id": identity}
        )
        expected = ExactRef(object_id=identity, version=str(current)) if current else None
        if cmd.expected_evidence != expected:
            raise WorkflowConflict("Structured Evidence correction base conflict")
        # Re-read only after the owner lock and potentially slow input checks.
        # The candidate TTL is independent of T02's still-valid Attempt lease.
        now = self._server_time(c)
        if (
            cmd.decided_at < candidate["created_at"]
            or cmd.decided_at > now
            or now >= candidate["expires_at"]
        ):
            raise ValueError("Verification time invalid or candidate expired")
        if cmd.market_available_at is not None and cmd.market_available_at > now:
            raise ValueError("Future available_at")
        if cmd.decision == "APPROVE" and candidate["validation"] != "PASS":
            raise ValueError("Failed validation cannot be promoted")
        verification_id = str(uuid4())
        action = cmd.model_dump(mode="json")
        c.execute(
            text("""INSERT INTO de.human_verifications
                  (id,candidate_id,candidate_hash,decision,action,recorded_at,request_id)
                  VALUES (:id,:candidate,:hash,:decision,CAST(:action AS jsonb),:now,:request)"""),
            {
                "id": verification_id,
                "candidate": candidate["id"],
                "hash": cmd.candidate_hash,
                "decision": cmd.decision,
                "action": encoded(action),
                "now": now,
                "request": claim.request_id,
            },
        )
        ref = None
        if cmd.decision == "APPROVE":
            version = int(current or 0) + 1
            ref = ExactRef(object_id=identity, version=str(version)).model_dump()
            content = {
                "candidate_id": candidate["id"],
                "candidate_hash": cmd.candidate_hash,
                "verification_id": verification_id,
                "verified_action": action,
                "facts": payload,
                "time": {
                    "event_period": "2026Q1",
                    "event_time": None,
                    "published_at": payload["raw_published_time"]["published_at"],
                    "published_precision": payload["raw_published_time"]["published_precision"],
                    "system_available_at": now.isoformat(),
                    "market_available_at": cmd.market_available_at.isoformat()
                    if cmd.market_available_at is not None
                    else None,
                    "ingested_at": payload["raw_ingested_at"],
                    "valid_from": None,
                    "created_at": now.isoformat(),
                },
                "supersedes": cmd.expected_evidence.model_dump() if cmd.expected_evidence else None,
            }
            c.execute(
                text("""INSERT INTO de.structured_evidence
                      (id,version,owner,contract_version,candidate_id,verification_id,content,
                       system_available_at,market_available_at,created_at)
                       VALUES (:id,:version,'de','de.structured-financial@1',
                               :candidate,:verification,
                              CAST(:content AS jsonb),:now,:available,:now)"""),
                {
                    "id": identity,
                    "version": version,
                    "candidate": candidate["id"],
                    "verification": verification_id,
                    "content": encoded(content),
                    "now": now,
                    "available": cmd.market_available_at,
                },
            )
        return {
            "verification_id": verification_id,
            "decision": cmd.decision,
            "candidate_id": candidate["id"],
            "structured_ref": ref,
        }

    def _freeze(self, c: Connection, cmd: Freeze, now: datetime) -> dict[str, Any]:
        if cmd.cutoff_at > cmd.requested_as_of or cmd.requested_as_of > now:
            raise ValueError("Invalid Context time boundary")
        if cmd.parent_context_ref is not None:
            parent = self._context(c, cmd.parent_context_ref)
            if parent["request_ref"] != cmd.request_ref.model_dump():
                raise WorkflowConflict("Parent Context request mismatch")
        members = []
        coverage: dict[str, Any] = {}
        for ref in cmd.members:
            row = self._structured(c, ref)
            available = (
                row["system_available_at"]
                if cmd.pit_mode == "SYSTEM_AVAILABLE"
                else row["market_available_at"]
            )
            if available is None or available > cmd.cutoff_at:
                raise ValueError("UNKNOWN/future available_at cannot enter Context")
            facts = row["content"]["facts"]
            coverage[ref.object_id + "@" + ref.version] = {
                k: [cell["state"] for cell in v["cells"]] if "cells" in v else v["state"]
                for k, v in facts["extraction"]["fields"].items()
            }
            members.append(
                {
                    "ref": ref.model_dump(),
                    "available_at": str(available),
                    "system_available_at": str(row["system_available_at"]),
                    "market_available_at": str(row["market_available_at"])
                    if row["market_available_at"]
                    else None,
                    "content": row["content"],
                    "backfilled": row["system_available_at"] > cmd.cutoff_at,
                }
            )
        context = {
            **cmd.model_dump(mode="json"),
            "members": members,
            "owner": "de",
            "contract_version": "de.research-context@1",
            "pit_integrity": "ENGINEERING_CHECKED",
            "coverage": coverage,
            "quality": "VERIFIED_WITH_EXPLICIT_GAPS"
            if any(
                token != "VALUE"
                for states in coverage.values()
                for value in states.values()
                for token in (value if isinstance(value, list) else [value])
                if token != "EXTRACTED"
            )
            else "VERIFIED",
            "conflicts": [],
            "claims_estimates": [],
            "events": [],
            "derived_features": [],
            "real_strict_pit": "UNKNOWN",
            "created_at": str(now),
        }
        context_id = str(uuid4())
        c.execute(
            text("""INSERT INTO de.research_contexts
                  (id,version,owner,contract_version,content_hash,content,created_at)
                  VALUES (:id,1,'de','de.research-context@1',
                          :hash,CAST(:content AS jsonb),:now)"""),
            {
                "id": context_id,
                "hash": content_hash(context),
                "content": encoded(context),
                "now": now,
            },
        )
        return {
            "context_ref": ExactRef(object_id=context_id, version="1").model_dump(),
            "context": context,
        }

    def _context(self, c: Connection, ref: ExactRef) -> dict[str, Any]:
        row = one(
            c,
            "SELECT * FROM de.research_contexts WHERE id=:id AND version=:version",
            id=ref.object_id,
            version=int(ref.version),
        )
        if content_hash(row["content"]) != row["content_hash"]:
            raise IntegrityError("Context hash mismatch")
        for member in row["content"]["members"]:
            self._structured(c, ExactRef.model_validate(member["ref"]))
        return cast(dict[str, Any], row["content"])

    def research_context(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        """Read-only public owner port; reconcile exact member content and time."""
        c = cast(Connection, transaction)
        exact_ref = ExactRef.model_validate(ref)
        context = self._context(c, exact_ref)
        for member in context["members"]:
            row = self._structured(c, ExactRef.model_validate(member["ref"]))
            available = row[
                "system_available_at"
                if context["pit_mode"] == "SYSTEM_AVAILABLE"
                else "market_available_at"
            ]
            if (
                member["content"] != row["content"]
                or available is None
                or datetime.fromisoformat(member["available_at"]) != available
                or available > datetime.fromisoformat(context["cutoff_at"])
            ):
                raise IntegrityError("Context member binding mismatch")
        return context

    def inspect(self, engine: Engine, run_id: str) -> dict[str, Any]:
        with engine.connect() as c:
            rows = (
                c.execute(
                    text("""SELECT r.content,p.id AS publication_id,r.id AS result_id
                    FROM de.t04_results r JOIN de.t04_publications p ON p.result_id=r.id
                    JOIN workflow.requests q ON q.completion_id=p.completion_id
                    WHERE q.run_id=:run"""),
                    {"run": run_id},
                )
                .mappings()
                .all()
            )
            for row in rows:
                result = row["content"]
                if "candidate_id" in result:
                    self._candidate(c, result["candidate_id"])
                if result.get("structured_ref") is not None:
                    self._structured(c, ExactRef.model_validate(result["structured_ref"]))
                if "context_ref" in result:
                    self._context(c, ExactRef.model_validate(result["context_ref"]))
            return {"results": [dict(row) for row in rows]}
