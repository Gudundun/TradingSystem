"""D&E-owned local CAS + transactional RAW Authority adapter."""

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol, cast
from uuid import uuid4

from sqlalchemy import Connection, Engine, text

from trading_system.de.contracts import DEFINITION, Submission
from trading_system.kernel.primitives import Ref, StableId, VersionId
from trading_system.platform.cas import IntegrityError, LocalCAS
from trading_system.workflow.contracts import Claim, WorkflowConflict


class EvidenceStagingCAS(Protocol):
    def put_bytes(self, content: bytes) -> str: ...


def stage(
    cas: EvidenceStagingCAS,
    pdf: Path,
    manifest: Path,
    usage_basis: Path,
    environment: str,
    *,
    require_fixture: bool = False,
) -> dict[str, Any]:
    submission = Submission.model_validate_json(manifest.read_bytes())
    if environment not in {"DEV", "TEST"} or (submission.fixture and environment != "TEST"):
        raise ValueError("Input/environment mismatch")
    if require_fixture and not submission.fixture:
        raise ValueError("Managed evidence admission requires a synthetic fixture")
    content = pdf.read_bytes()
    # Envelope validation only. Identity is attested, not inferred from the filename.
    # A full PDF parser and financial extraction belong to T04.
    if not content.startswith(b"%PDF-") or not content.rstrip().endswith(b"%%EOF"):
        raise IntegrityError("PDF envelope invalid")
    basis = usage_basis.read_bytes()
    if not basis.strip():
        raise ValueError("Source Usage evidence is missing")
    key = cas.put_bytes(content)
    basis_key = cas.put_bytes(basis)
    return {
        "submission": submission.model_dump(mode="json"),
        "storage_key": key,
        "usage_basis_key": basis_key,
        "byte_length": len(content),
    }


class EvidenceCapability:
    definition = DEFINITION

    def __init__(self, cas: LocalCAS, environment: str) -> None:
        if environment not in {"DEV", "TEST"}:
            raise ValueError("Evidence refuses PROD")
        self.cas = cas
        self.environment = environment

    def validate(self, transaction: object, inputs: dict[str, Any]) -> None:
        submission = Submission.model_validate(inputs["submission"])
        if submission.fixture and self.environment != "TEST":
            raise ValueError("Fixture is TEST-only")
        content = self.cas.read(inputs["storage_key"])
        if (
            len(content) != inputs["byte_length"]
            or not content.startswith(b"%PDF-")
            or not content.rstrip().endswith(b"%%EOF")
        ):
            raise IntegrityError("Staged PDF mismatch")
        if not self.cas.read(inputs["usage_basis_key"]).strip():
            raise IntegrityError("Source Usage evidence missing")
        # DB server time, never file timestamps or inferred historical availability.
        c = cast(Connection, transaction)
        now = cast(datetime, c.scalar(text("SELECT clock_timestamp()")))
        if submission.usage.reviewed_at > now or (
            submission.first_observed_at is not None and submission.first_observed_at > now
        ):
            raise ValueError("Future observation or Source Usage review")
        origin = c.scalar(
            text("SELECT origin_request_id FROM de.evidence WHERE sha256=:sha"),
            {"sha": inputs["storage_key"].rsplit("/", 1)[-1]},
        )
        if origin is not None:
            keys = c.scalars(
                text("SELECT usage_basis_key FROM de.lineage WHERE request_id=:origin"),
                {"origin": origin},
            ).all()
            if not keys:
                raise IntegrityError("Authority origin lineage is missing")
            for key in keys:
                self.cas.verify(key)

    def publication(self, transaction: object, completion_id: str) -> str | None:
        c = cast(Connection, transaction)
        result = c.scalar(
            text("SELECT result_id FROM de.publications WHERE completion_id=:id"),
            {"id": completion_id},
        )
        return str(result) if result is not None else None

    def publish(
        self, transaction: object, inputs: dict[str, Any], claim: Claim, now: datetime
    ) -> str:
        c = cast(Connection, transaction)
        existing = self.publication(c, claim.completion_id)
        if existing is not None:
            return existing
        submission = Submission.model_validate(inputs["submission"])
        digest = inputs["storage_key"].rsplit("/", 1)[-1]
        doc = ("FIXTURE:" if submission.fixture else "REAL:") + "002594.SZ:2026Q1:2026-019"
        # One document writer at a time, across distinct intake keys/runs.
        c.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:doc,0))"), {"doc": doc})
        old = (
            c.execute(
                text("SELECT * FROM de.evidence WHERE document_identity=:doc OR sha256=:sha"),
                {"doc": doc, "sha": digest},
            )
            .mappings()
            .all()
        )
        identity_metadata = submission.model_dump(
            mode="json",
            exclude={"sources", "usage", "identity_attested_by", "first_observed_at", "cutoff"},
        )
        if old:
            if (
                len(old) != 1
                or old[0]["sha256"] != digest
                or old[0]["document_identity"] != doc
                or old[0]["metadata"] != identity_metadata
            ):
                raise WorkflowConflict(
                    "Document/source content conflict; correction requires a new authorized version"
                )
            evidence_id = str(old[0]["id"])
        else:
            evidence_id = "raw:" + digest
            c.execute(
                text("""INSERT INTO de.raw_artifacts
                (sha256,storage_key,byte_length,media_type,ingested_at)
                VALUES (:sha,:key,:size,'application/pdf',:now)"""),
                {
                    "sha": digest,
                    "key": inputs["storage_key"],
                    "size": inputs["byte_length"],
                    "now": now,
                },
            )
            c.execute(
                text("""INSERT INTO de.evidence
                (id,version,owner,contract_version,sha256,document_identity,fixture,
                 origin_request_id,metadata,ingested_at)
                VALUES (:id,'1','de','de.raw-evidence@1',:sha,:doc,:fixture,:origin,
                        CAST(:meta AS jsonb),:now)"""),
                {
                    "id": evidence_id,
                    "sha": digest,
                    "doc": doc,
                    "fixture": submission.fixture,
                    "origin": claim.request_id,
                    "meta": json.dumps(identity_metadata),
                    "now": now,
                },
            )
        for source in submission.sources:
            c.execute(
                text("INSERT INTO de.sources(id,role) VALUES (:id,:role) ON CONFLICT DO NOTHING"),
                {"id": source.source_id, "role": source.role},
            )
            c.execute(
                text("""INSERT INTO de.lineage
                (id,evidence_id,source_id,url,relation,independence_group,submission,usage_basis_key,
                 run_id,request_id,attempt_id,recorded_at)
                VALUES (:id,:evidence,:source,:url,:relation,:evidence,CAST(:submission AS jsonb),
                        :basis,:run,:request,:attempt,:now)"""),
                {
                    "id": str(uuid4()),
                    "evidence": evidence_id,
                    "source": source.source_id,
                    "url": source.url,
                    "relation": "PRIMARY_ARTIFACT"
                    if source.role == "PRIMARY"
                    else "SAME_ARTIFACT_MIRROR",
                    "submission": json.dumps(inputs["submission"]),
                    "basis": inputs["usage_basis_key"],
                    "run": claim.run_id,
                    "request": claim.request_id,
                    "attempt": claim.attempt_id,
                    "now": now,
                },
            )
        result, publication = str(uuid4()), str(uuid4())
        c.execute(
            text("""INSERT INTO de.results
            (id,completion_id,evidence_id,evidence_version,created_at)
            VALUES (:id,:key,:ref,'1',:now)"""),
            {"id": result, "key": claim.completion_id, "ref": evidence_id, "now": now},
        )
        c.execute(
            text("""INSERT INTO de.publications
            (id,completion_id,result_id,attempt_id,published_at)
            VALUES (:id,:key,:result,:attempt,:now)"""),
            {
                "id": publication,
                "key": claim.completion_id,
                "result": result,
                "attempt": claim.attempt_id,
                "now": now,
            },
        )
        c.execute(
            text("INSERT INTO de.outbox(id,result_id) VALUES (:id,:result)"),
            {"id": publication, "result": result},
        )
        return result

    def inspect(self, engine: Engine, run_id: str) -> dict[str, Any]:
        with engine.connect() as c:
            rows = (
                c.execute(
                    text("""SELECT e.*,a.storage_key,a.byte_length,
                q.id AS request_id,r.id AS result_id,p.id AS publication_id,p.published_at
                FROM de.evidence e JOIN de.raw_artifacts a ON a.sha256=e.sha256
                JOIN de.results r ON r.evidence_id=e.id
                JOIN de.publications p ON p.result_id=r.id
                JOIN workflow.requests q ON q.completion_id=p.completion_id WHERE q.run_id=:run"""),
                    {"run": run_id},
                )
                .mappings()
                .all()
            )
            results = []
            for row in rows:
                self.cas.verify(row["storage_key"])
                lineages = (
                    c.execute(
                        text(
                            "SELECT * FROM de.lineage WHERE evidence_id=:id AND request_id=:request"
                        ),
                        {"id": row["id"], "request": row["request_id"]},
                    )
                    .mappings()
                    .all()
                )
                authority_lineage = (
                    c.execute(
                        text(
                            "SELECT * FROM de.lineage WHERE evidence_id=:id AND request_id=:origin"
                        ),
                        {"id": row["id"], "origin": row["origin_request_id"]},
                    )
                    .mappings()
                    .all()
                )
                if not lineages or not authority_lineage:
                    raise IntegrityError("Required exact lineage is missing")
                for lineage in [*lineages, *authority_lineage]:
                    self.cas.verify(lineage["usage_basis_key"])
                results.append(
                    {
                        **dict(row),
                        "ref": asdict(
                            Ref[Submission](StableId(row["id"]), VersionId(row["version"]))
                        ),
                        "lineage": [dict(item) for item in lineages],
                        "authority_lineage": [dict(item) for item in authority_lineage],
                        "independent_evidence_count": 1,
                        "integrity": "VERIFIED",
                    }
                )
            return {"evidence": results}
