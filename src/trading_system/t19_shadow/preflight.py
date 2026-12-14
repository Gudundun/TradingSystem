"""Read-only T19 Phase-1 preflight for the isolated Phase-2 PG18 deployment."""

from __future__ import annotations

import ast
import hashlib
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, ValidationError

from trading_system.de.market_feed.tencent_adapter import TencentQuoteAdapter
from trading_system.de.market_feed_contracts import FeedQuoteSnapshot
from trading_system.de.real_pdf_extraction import (
    QuarterlyExtractionResult,
    extract_quarterly_pdf,
)
from trading_system.model.openai_adapter import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    LOOPBACK_HOSTS,
    OpenAICompatibleConfig,
)
from trading_system.t19_shadow.contracts import (
    GateDecisionRecord,
    GateName,
    T19Mode,
    T19ShadowRunSnapshot,
)

EXPECTED_ALEMBIC_HEAD = "0026_scheduler"
DEFAULT_DB_HOST = "127.0.0.1"
DEFAULT_DB_PORT = 55432
DEFAULT_STORAGE_ROOT = Path.home() / ".trading-system"
DEFAULT_TDX_ROOT = Path(r"D:\new_tdx")
DEFAULT_QUOTE_SYMBOL = "002594.SZ"
DEFAULT_PROBE_TIMEOUT_SECONDS = 3.0
MAX_MODELS_RESPONSE_BYTES = 1_048_576
MAX_PDF_BYTES = 50 * 1024 * 1024

_T19_TABLES = ("t19_runs", "t19_gate_artifacts", "t19_gate_decisions")
_INVALID_LITERAL = object()

POSTGRES_T19_SCHEMA_DDL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS t19_runs (
        run_id TEXT PRIMARY KEY,
        created_at TIMESTAMPTZ NOT NULL,
        environment TEXT NOT NULL,
        portfolio_mode TEXT NOT NULL,
        execution_mode TEXT NOT NULL,
        approval_path TEXT NOT NULL,
        symbol TEXT NOT NULL,
        initial_cash_cny TEXT NOT NULL,
        report_period TEXT NOT NULL,
        announcement_no TEXT NOT NULL,
        pdf_filename TEXT NOT NULL,
        pdf_sha256 TEXT NOT NULL,
        pdf_cas_key TEXT NOT NULL,
        CONSTRAINT t19_runs_environment_check
            CHECK (environment IN ('PROD', 'TEST', 'DEV')),
        CONSTRAINT t19_runs_shadow_human_only
            CHECK (
                portfolio_mode = 'SHADOW'
                AND execution_mode = 'SHADOW'
                AND approval_path = 'HUMAN'
            )
    )
    """.strip(),
    """
    CREATE TABLE IF NOT EXISTS t19_gate_artifacts (
        artifact_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES t19_runs(run_id),
        gate TEXT NOT NULL,
        created_at TIMESTAMPTZ NOT NULL,
        payload_cas_key TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        CONSTRAINT t19_gate_artifacts_gate_check CHECK (
            gate IN (
                'GATE_1_EVIDENCE',
                'GATE_2_RESEARCH',
                'GATE_3_DECISION_PLAN',
                'GATE_4_ACTION_LEDGER'
            )
        ),
        CONSTRAINT t19_gate_artifacts_run_gate_unique UNIQUE (run_id, gate)
    )
    """.strip(),
    """
    CREATE TABLE IF NOT EXISTS t19_gate_decisions (
        event_id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES t19_runs(run_id),
        gate TEXT NOT NULL,
        verdict TEXT NOT NULL CHECK (verdict IN ('APPROVE', 'REJECT')),
        reviewer TEXT NOT NULL,
        notes TEXT NOT NULL,
        decided_at TIMESTAMPTZ NOT NULL,
        artifact_sha256 TEXT NOT NULL,
        CONSTRAINT t19_gate_decisions_gate_check CHECK (
            gate IN (
                'GATE_1_EVIDENCE',
                'GATE_2_RESEARCH',
                'GATE_3_DECISION_PLAN',
                'GATE_4_ACTION_LEDGER'
            )
        ),
        CONSTRAINT t19_gate_decisions_run_gate_unique UNIQUE (run_id, gate)
    )
    """.strip(),
    """
    CREATE OR REPLACE FUNCTION t19_reject_mutation()
    RETURNS trigger
    LANGUAGE plpgsql
    AS $t19$
    BEGIN
        RAISE EXCEPTION '% is append-only', TG_TABLE_NAME
            USING ERRCODE = '23514';
    END;
    $t19$
    """.strip(),
    "DROP TRIGGER IF EXISTS trg_t19_runs_no_mutation ON t19_runs",
    """
    CREATE TRIGGER trg_t19_runs_no_mutation
    BEFORE UPDATE OR DELETE ON t19_runs
    FOR EACH ROW EXECUTE FUNCTION t19_reject_mutation()
    """.strip(),
    "DROP TRIGGER IF EXISTS trg_t19_gate_artifacts_no_mutation ON t19_gate_artifacts",
    """
    CREATE TRIGGER trg_t19_gate_artifacts_no_mutation
    BEFORE UPDATE OR DELETE ON t19_gate_artifacts
    FOR EACH ROW EXECUTE FUNCTION t19_reject_mutation()
    """.strip(),
    "DROP TRIGGER IF EXISTS trg_t19_gate_decisions_no_mutation ON t19_gate_decisions",
    """
    CREATE TRIGGER trg_t19_gate_decisions_no_mutation
    BEFORE UPDATE OR DELETE ON t19_gate_decisions
    FOR EACH ROW EXECUTE FUNCTION t19_reject_mutation()
    """.strip(),
)


@runtime_checkable
class T19StoreProtocol(Protocol):
    """Persistence contract mirrored from the current T19ShadowStore methods."""

    def create_run_with_gate1(
        self,
        *,
        run_id: str,
        created_at: datetime,
        mode: T19Mode,
        symbol: str,
        initial_cash_cny: str,
        report_period: str,
        announcement_no: str,
        pdf_filename: str,
        pdf_sha256: str,
        pdf_cas_key: str,
        artifact_id: str,
        gate1_payload: dict[str, Any],
    ) -> tuple[str, str]: ...

    def put_gate_artifact(
        self,
        *,
        artifact_id: str,
        run_id: str,
        gate: GateName,
        created_at: datetime,
        payload: dict[str, Any],
    ) -> tuple[str, str]: ...

    def put_decision(self, record: GateDecisionRecord) -> None: ...

    def put_decision_and_artifact(
        self,
        record: GateDecisionRecord,
        *,
        artifact_id: str,
        next_gate: GateName,
        created_at: datetime,
        payload: dict[str, Any],
    ) -> tuple[str, str]: ...

    def get_artifact_sha256(self, run_id: str, gate: GateName) -> str | None: ...

    def get_run(self, run_id: str) -> T19ShadowRunSnapshot: ...

    def list_runs(self, *, limit: int = 50) -> list[T19ShadowRunSnapshot]: ...


class QuoteSnapshotLike(Protocol):
    @property
    def symbol(self) -> str: ...

    @property
    def last_price(self) -> Decimal: ...

    @property
    def quote_at(self) -> datetime: ...

    @property
    def provider(self) -> str: ...


class QuoteAdapterProtocol(Protocol):
    def fetch_snapshots(
        self, symbols: Sequence[str]
    ) -> tuple[tuple[FeedQuoteSnapshot, ...], bytes]: ...


MagpieProbe = Callable[[str, str, float], tuple[bool, tuple[str, ...], str | None]]
QuoteProbe = Callable[[str], QuoteSnapshotLike]
PdfExtractor = Callable[[bytes], QuarterlyExtractionResult]


class PreflightCheckItem(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    check_id: str
    title: str
    status: Literal["PASS", "WARN", "FAIL", "SKIP"]
    required: bool
    detail: str
    evidence: dict[str, Any]


class T19ProdPreflightReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["t19.prod-preflight@1"] = "t19.prod-preflight@1"
    checked_at: datetime
    ready_for_phase2_pg18: bool
    pass_count: int
    warn_count: int
    fail_count: int
    checks: tuple[PreflightCheckItem, ...]


class _ProbeError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise _ProbeError("REDIRECT_REFUSED")


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())
_ALLOWED_PROBE_ERROR_RE = re.compile(
    r"^(?:TIMEOUT|NETWORK_ERROR|MALFORMED_RESPONSE|REDIRECT_REFUSED|"
    r"PROBE_FAILED|PROBE_EXCEPTION|HTTP_ERROR|HTTP_[1-5][0-9]{2})$"
)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _safe_url_host(base_url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(base_url.strip())
        host = parsed.hostname
    except ValueError:
        return "<invalid>"
    if not host or len(host) > 253:
        return "<invalid>"
    allowed_host_chars = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-:_[]"
    if any(character not in allowed_host_chars for character in host):
        return "<invalid>"
    return host


def _safe_probe_error(value: str | None) -> str:
    if value is not None and _ALLOWED_PROBE_ERROR_RE.fullmatch(value) is not None:
        return value
    return "PROBE_FAILED"


def _literal_value(node: ast.AST) -> object:
    try:
        return ast.literal_eval(node)
    except ValueError, SyntaxError:
        return _INVALID_LITERAL


def _migration_revision(path: Path) -> tuple[str, tuple[str, ...]]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    values: dict[str, object] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                    values[target.id] = _literal_value(statement.value)
        elif isinstance(statement, ast.AnnAssign):
            target = statement.target
            if (
                isinstance(target, ast.Name)
                and target.id in {"revision", "down_revision"}
                and statement.value is not None
            ):
                values[target.id] = _literal_value(statement.value)
    revision = values.get("revision", _INVALID_LITERAL)
    down_revision = values.get("down_revision", _INVALID_LITERAL)
    if not isinstance(revision, str) or not revision:
        raise ValueError("missing revision")
    if down_revision is None:
        return revision, ()
    if isinstance(down_revision, str):
        if not down_revision:
            raise ValueError("empty down_revision")
        return revision, (down_revision,)
    if isinstance(down_revision, (tuple, list)):
        parents: list[str] = []
        for parent in down_revision:
            if not isinstance(parent, str) or not parent:
                raise ValueError("invalid down_revision")
            parents.append(parent)
        return revision, tuple(parents)
    raise ValueError("invalid down_revision")


def _check_safety_mode_locked() -> PreflightCheckItem:
    baseline: dict[str, object] = {
        "environment": "TEST",
        "portfolio_mode": "SHADOW",
        "execution_mode": "SHADOW",
        "approval_path": "HUMAN",
    }
    baseline_valid = True
    try:
        T19Mode.model_validate(baseline)
    except ValidationError:
        baseline_valid = False

    rejected: list[str] = []
    unexpectedly_accepted: list[str] = []
    for field, value in (
        ("portfolio_mode", "LIVE"),
        ("execution_mode", "LIVE"),
        ("approval_path", "AUTO"),
    ):
        candidate: dict[str, object] = {**baseline, field: value}
        try:
            T19Mode.model_validate(candidate)
        except ValidationError:
            rejected.append(field)
        else:
            unexpectedly_accepted.append(field)

    ready = baseline_valid and not unexpectedly_accepted
    if ready:
        detail = "T19Mode rejects LIVE modes and AUTO approval"
    else:
        detail = (
            f"T19Mode safety lock failed; unexpected={unexpectedly_accepted}, "
            f"baseline_valid={baseline_valid}"
        )
    return PreflightCheckItem(
        check_id="SAFETY_MODE_LOCKED",
        title="T19 mode rejects LIVE execution and AUTO approval",
        status="PASS" if ready else "FAIL",
        required=True,
        detail=detail,
        evidence={
            "rejected_fields": rejected,
            "unexpectedly_accepted": unexpectedly_accepted,
            "baseline_valid": baseline_valid,
        },
    )


def _check_alembic_single_head(versions_dir: Path) -> PreflightCheckItem:
    if not versions_dir.is_dir():
        return PreflightCheckItem(
            check_id="ALEMBIC_SINGLE_HEAD",
            title="Alembic migration chain has one expected linear head",
            status="FAIL",
            required=True,
            detail="Alembic versions directory is missing",
            evidence={"versions_dir": str(versions_dir), "error": "VERSIONS_DIR_MISSING"},
        )

    revisions: dict[str, tuple[str, ...]] = {}
    parse_errors: list[str] = []
    duplicate_revisions: list[str] = []
    for path in sorted(versions_dir.glob("*.py")):
        if path.name == "__init__.py":
            continue
        try:
            revision, parents = _migration_revision(path)
        except OSError, SyntaxError, UnicodeDecodeError, ValueError:
            parse_errors.append(path.name)
            continue
        if revision in revisions:
            duplicate_revisions.append(revision)
            continue
        revisions[revision] = parents

    if not revisions:
        return PreflightCheckItem(
            check_id="ALEMBIC_SINGLE_HEAD",
            title="Alembic migration chain has one expected linear head",
            status="FAIL",
            required=True,
            detail="No readable Alembic revisions found",
            evidence={
                "versions_dir": str(versions_dir),
                "revision_count": 0,
                "parse_errors": parse_errors,
            },
        )

    referenced: set[str] = {parent for parents in revisions.values() for parent in parents}
    missing_parents = sorted(parent for parent in referenced if parent not in revisions)
    children: dict[str, list[str]] = {revision: [] for revision in revisions}
    for revision, parents in revisions.items():
        for parent in parents:
            if parent in children:
                children[parent].append(revision)
    branch_points = sorted(
        parent
        for parent, revisions_under_parent in children.items()
        if len(revisions_under_parent) > 1
    )
    merge_points = sorted(revision for revision, parents in revisions.items() if len(parents) > 1)
    roots = sorted(revision for revision, parents in revisions.items() if not parents)
    heads = sorted(revision for revision in revisions if revision not in referenced)

    reachable: set[str] = set()
    stack = list(heads)
    while stack:
        current = stack.pop()
        if current in reachable or current not in revisions:
            continue
        reachable.add(current)
        stack.extend(revisions[current])
    unreachable_revisions = sorted(set(revisions) - reachable)

    single_head = heads[0] if len(heads) == 1 else None
    ready = (
        not parse_errors
        and not duplicate_revisions
        and not missing_parents
        and single_head == EXPECTED_ALEMBIC_HEAD
        and not branch_points
        and not merge_points
        and len(roots) == 1
        and not unreachable_revisions
    )
    evidence = {
        "versions_dir": str(versions_dir),
        "revision_count": len(revisions),
        "head": single_head,
        "heads": heads,
        "roots": roots,
        "branch_points": branch_points,
        "merge_points": merge_points,
        "missing_parents": missing_parents,
        "duplicate_revisions": sorted(duplicate_revisions),
        "unreachable_revisions": unreachable_revisions,
        "parse_errors": parse_errors,
    }
    if ready:
        detail = f"Single linear Alembic head {single_head} across {len(revisions)} revisions"
    else:
        detail = (
            f"Alembic chain invalid: heads={heads}, branch_points={branch_points}, "
            f"missing_parents={missing_parents}"
        )
    return PreflightCheckItem(
        check_id="ALEMBIC_SINGLE_HEAD",
        title="Alembic migration chain has one expected linear head",
        status="PASS" if ready else "FAIL",
        required=True,
        detail=detail,
        evidence=evidence,
    )


def _check_storage_outside_repo(storage_root: Path, repo_root: Path) -> PreflightCheckItem:
    is_absolute = storage_root.is_absolute()
    is_link = storage_root.is_symlink() or storage_root.is_junction()
    resolved_storage = storage_root.resolve(strict=False) if is_absolute else None
    inside_repo = False
    if resolved_storage is not None:
        inside_repo = resolved_storage == repo_root or repo_root in resolved_storage.parents
    ready = is_absolute and not is_link and not inside_repo
    if ready:
        detail = "Storage root is absolute, outside the source checkout, and not a link"
    else:
        detail = (
            f"Storage root invalid: absolute={is_absolute}, link={is_link}, "
            f"inside_repo={inside_repo}"
        )
    return PreflightCheckItem(
        check_id="STORAGE_OUTSIDE_REPO",
        title="Runtime storage stays outside the source checkout",
        status="PASS" if ready else "FAIL",
        required=True,
        detail=detail,
        evidence={
            "storage_root": str(storage_root),
            "resolved_storage_root": (
                str(resolved_storage) if resolved_storage is not None else None
            ),
            "repo_root": str(repo_root),
            "is_absolute": is_absolute,
            "is_link": is_link,
            "inside_repo": inside_repo,
        },
    )


def _check_db_host_loopback(db_host: str, db_port: int) -> PreflightCheckItem:
    host_ok = db_host in LOOPBACK_HOSTS
    port_ok = isinstance(db_port, int) and not isinstance(db_port, bool) and 1 <= db_port <= 65535
    ready = host_ok and port_ok
    if ready:
        detail = f"Database target {db_host}:{db_port} is loopback on a valid port"
    else:
        detail = "Database target must use 127.0.0.1, localhost, or ::1 and a valid port"
    return PreflightCheckItem(
        check_id="DB_HOST_LOOPBACK",
        title="Target PostgreSQL endpoint is loopback only",
        status="PASS" if ready else "FAIL",
        required=True,
        detail=detail,
        evidence={
            "db_host": db_host,
            "db_port": db_port,
            "loopback": host_ok,
            "port_in_range": port_ok,
        },
    )


def _probe_magpie_models(
    base_url: str, _model: str, timeout: float
) -> tuple[bool, tuple[str, ...], str | None]:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/models",
        headers={
            "Accept": "application/json",
            "User-Agent": "TradingSystem-T19-preflight/1",
        },
        method="GET",
    )
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=timeout) as response:
            status_value: object = getattr(response, "status", 200)
            body = response.read(MAX_MODELS_RESPONSE_BYTES + 1)
    except _ProbeError as exc:
        return False, (), exc.code
    except urllib.error.HTTPError as exc:
        return False, (), f"HTTP_{exc.code}"
    except TimeoutError:
        return False, (), "TIMEOUT"
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return False, (), "TIMEOUT"
        return False, (), "NETWORK_ERROR"
    except OSError, http.client.HTTPException:
        return False, (), "NETWORK_ERROR"
    if not isinstance(status_value, int) or not 200 <= status_value < 300:
        return False, (), "HTTP_ERROR"
    if len(body) > MAX_MODELS_RESPONSE_BYTES:
        return False, (), "MALFORMED_RESPONSE"
    try:
        document: object = json.loads(body)
    except ValueError, UnicodeDecodeError:
        return False, (), "MALFORMED_RESPONSE"
    if not isinstance(document, dict):
        return False, (), "MALFORMED_RESPONSE"
    entries: object = document.get("data")
    if not isinstance(entries, list):
        return False, (), "MALFORMED_RESPONSE"
    model_ids: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        identifier: object = entry.get("id")
        if isinstance(identifier, str) and identifier:
            model_ids.append(identifier)
    return True, tuple(model_ids), None


def _check_magpie_loopback_health(
    *,
    base_url: str,
    model: str,
    probe_live: bool,
    timeout: float,
    magpie_probe: MagpieProbe | None,
) -> PreflightCheckItem:
    safe_host = _safe_url_host(base_url)
    try:
        config = OpenAICompatibleConfig(
            base_url=base_url,
            model=model,
            allow_remote=False,
        )
    except ValueError:
        return PreflightCheckItem(
            check_id="MAGPIE_LOOPBACK_HEALTH",
            title="Local Magpie endpoint is loopback and lists the target model",
            status="FAIL",
            required=True,
            detail="Model endpoint is invalid, non-loopback, or embeds credentials",
            evidence={
                "host": safe_host,
                "probe_live": probe_live,
                "error": "INVALID_OR_NON_LOOPBACK_ENDPOINT",
            },
        )
    if config.host not in LOOPBACK_HOSTS:
        return PreflightCheckItem(
            check_id="MAGPIE_LOOPBACK_HEALTH",
            title="Local Magpie endpoint is loopback and lists the target model",
            status="FAIL",
            required=True,
            detail="Model endpoint host is not loopback",
            evidence={
                "host": config.host,
                "probe_live": probe_live,
                "error": "NON_LOOPBACK_ENDPOINT",
            },
        )

    parsed_origin = urllib.parse.urlsplit(config.base_url)
    origin_url = f"{parsed_origin.scheme}://{parsed_origin.netloc}"
    evidence: dict[str, Any] = {
        "endpoint_origin": origin_url,
        "host": config.host,
        "model": model,
        "probe_live": probe_live,
    }
    if not probe_live:
        return PreflightCheckItem(
            check_id="MAGPIE_LOOPBACK_HEALTH",
            title="Local Magpie endpoint is loopback and lists the target model",
            status="SKIP",
            required=True,
            detail="Live Magpie probe disabled (probe_live=False)",
            evidence=evidence,
        )

    probe = magpie_probe or _probe_magpie_models
    try:
        reachable, model_ids, raw_error = probe(config.base_url, model, timeout)
    except TimeoutError:
        return PreflightCheckItem(
            check_id="MAGPIE_LOOPBACK_HEALTH",
            title="Local Magpie endpoint is loopback and lists the target model",
            status="FAIL",
            required=True,
            detail="Magpie probe timed out",
            evidence={**evidence, "error": "TIMEOUT"},
        )
    except Exception:
        return PreflightCheckItem(
            check_id="MAGPIE_LOOPBACK_HEALTH",
            title="Local Magpie endpoint is loopback and lists the target model",
            status="FAIL",
            required=True,
            detail="Magpie probe raised an unexpected failure",
            evidence={**evidence, "error": "PROBE_EXCEPTION"},
        )
    if not reachable:
        error_code = _safe_probe_error(raw_error)
        return PreflightCheckItem(
            check_id="MAGPIE_LOOPBACK_HEALTH",
            title="Local Magpie endpoint is loopback and lists the target model",
            status="FAIL",
            required=True,
            detail=f"Magpie probe failed: {error_code}",
            evidence={**evidence, "error": error_code},
        )
    model_found = model in model_ids
    if not model_found:
        return PreflightCheckItem(
            check_id="MAGPIE_LOOPBACK_HEALTH",
            title="Local Magpie endpoint is loopback and lists the target model",
            status="FAIL",
            required=True,
            detail="Magpie endpoint is reachable but does not list the target model",
            evidence={
                **evidence,
                "model_count": len(model_ids),
                "model_found": False,
            },
        )
    return PreflightCheckItem(
        check_id="MAGPIE_LOOPBACK_HEALTH",
        title="Local Magpie endpoint is loopback and lists the target model",
        status="PASS",
        required=True,
        detail="Loopback Magpie endpoint lists the target model",
        evidence={
            **evidence,
            "model_count": len(model_ids),
            "model_found": True,
        },
    )


def _check_market_feed_readiness(
    *,
    probe_live: bool,
    symbol: str,
    tdx_root: Path,
    timeout: float,
    quote_probe: QuoteProbe | None,
    quote_adapter: QuoteAdapterProtocol | None,
) -> PreflightCheckItem:
    if not probe_live:
        return PreflightCheckItem(
            check_id="MARKET_FEED_READINESS",
            title="Market quote and local TDX directory are available",
            status="SKIP",
            required=False,
            detail="Live market probe disabled (probe_live=False)",
            evidence={"symbol": symbol, "probe_live": False},
        )

    try:
        tdx_exists = tdx_root.is_dir()
    except OSError:
        tdx_exists = False
    snapshot: QuoteSnapshotLike | None = None
    error_code: str | None = None
    try:
        if quote_probe is not None:
            snapshot = quote_probe(symbol)
        elif quote_adapter is not None:
            snapshots, _raw_bytes = quote_adapter.fetch_snapshots([symbol])
            snapshot = snapshots[0] if snapshots else None
        else:
            adapter = TencentQuoteAdapter(timeout=timeout)
            snapshots, _raw_bytes = adapter.fetch_snapshots([symbol])
            snapshot = snapshots[0] if snapshots else None
    except TimeoutError:
        error_code = "QUOTE_TIMEOUT"
    except Exception:
        error_code = "QUOTE_PROBE_FAILED"

    if snapshot is not None:
        if snapshot.symbol != symbol:
            error_code = "SYMBOL_MISMATCH"
            snapshot = None
        elif snapshot.last_price <= 0:
            error_code = "INVALID_PRICE"
            snapshot = None
    elif error_code is None:
        error_code = "EMPTY_QUOTE"

    evidence: dict[str, Any] = {
        "symbol": symbol,
        "tdx_root": str(tdx_root),
        "tdx_exists": tdx_exists,
        "quote_ok": snapshot is not None,
    }
    if snapshot is not None:
        evidence["last_price"] = str(snapshot.last_price)
        evidence["quote_at"] = snapshot.quote_at.isoformat()
        evidence["provider"] = snapshot.provider
    if error_code is not None:
        evidence["error"] = error_code

    if snapshot is not None and tdx_exists:
        return PreflightCheckItem(
            check_id="MARKET_FEED_READINESS",
            title="Market quote and local TDX directory are available",
            status="PASS",
            required=False,
            detail=f"Quote for {symbol} and local TDX directory are available",
            evidence=evidence,
        )
    missing_parts: list[str] = []
    if snapshot is None:
        missing_parts.append("market quote")
    if not tdx_exists:
        missing_parts.append("TDX directory")
    return PreflightCheckItem(
        check_id="MARKET_FEED_READINESS",
        title="Market quote and local TDX directory are available",
        status="WARN",
        required=False,
        detail=f"Optional market feed warning: unavailable {', '.join(missing_parts)}",
        evidence=evidence,
    )


def _check_input_pdf_verified(
    pdf_path: Path | None,
    pdf_extractor: PdfExtractor | None,
) -> PreflightCheckItem:
    if pdf_path is None:
        return PreflightCheckItem(
            check_id="INPUT_PDF_VERIFIED",
            title="Input quarterly PDF passes deterministic extraction",
            status="SKIP",
            required=False,
            detail="No pdf_path supplied; PDF verification skipped",
            evidence={"pdf_path": None},
        )

    raw_pdf_str = str(pdf_path)
    evidence: dict[str, Any] = {"pdf_filename": pdf_path.name}
    if raw_pdf_str.startswith(("\\\\", "//")):
        return PreflightCheckItem(
            check_id="INPUT_PDF_VERIFIED",
            title="Input quarterly PDF passes deterministic extraction",
            status="FAIL",
            required=True,
            detail="UNC/network PDF paths are refused",
            evidence=evidence,
        )
    if pdf_path.is_symlink() or not pdf_path.is_file():
        return PreflightCheckItem(
            check_id="INPUT_PDF_VERIFIED",
            title="Input quarterly PDF passes deterministic extraction",
            status="FAIL",
            required=True,
            detail="Input PDF does not exist or is not a regular local file",
            evidence=evidence,
        )
    try:
        file_size = pdf_path.stat().st_size
    except OSError:
        return PreflightCheckItem(
            check_id="INPUT_PDF_VERIFIED",
            title="Input quarterly PDF passes deterministic extraction",
            status="FAIL",
            required=True,
            detail="Input PDF metadata could not be read",
            evidence=evidence,
        )
    evidence["file_size_bytes"] = file_size
    if file_size <= 0 or file_size > MAX_PDF_BYTES:
        return PreflightCheckItem(
            check_id="INPUT_PDF_VERIFIED",
            title="Input quarterly PDF passes deterministic extraction",
            status="FAIL",
            required=True,
            detail=f"Input PDF size ({file_size} bytes) exceeds allowed limit",
            evidence=evidence,
        )
    try:
        content = pdf_path.read_bytes()
    except OSError:
        return PreflightCheckItem(
            check_id="INPUT_PDF_VERIFIED",
            title="Input quarterly PDF passes deterministic extraction",
            status="FAIL",
            required=True,
            detail="Input PDF could not be read",
            evidence=evidence,
        )

    digest = hashlib.sha256(content).hexdigest()
    evidence["pdf_sha256"] = digest
    extractor = pdf_extractor or extract_quarterly_pdf
    try:
        result = extractor(content)
    except Exception:
        return PreflightCheckItem(
            check_id="INPUT_PDF_VERIFIED",
            title="Input quarterly PDF passes deterministic extraction",
            status="FAIL",
            required=True,
            detail="PDF extractor raised an unexpected failure",
            evidence=evidence,
        )

    identity = result.identity
    evidence.update(
        {
            "validation": result.validation,
            "extractor": result.extractor,
            "page_count": result.page_count,
            "metric_count": len(result.metrics),
            "announcement_no": (identity.announcement_no if identity is not None else None),
            "report_period": identity.report_period if identity is not None else None,
            "errors_count": len(result.errors),
        }
    )
    if result.raw_sha256 != digest:
        return PreflightCheckItem(
            check_id="INPUT_PDF_VERIFIED",
            title="Input quarterly PDF passes deterministic extraction",
            status="FAIL",
            required=True,
            detail="Extractor SHA-256 does not match input PDF bytes",
            evidence=evidence,
        )
    if result.validation != "PASS" or identity is None:
        return PreflightCheckItem(
            check_id="INPUT_PDF_VERIFIED",
            title="Input quarterly PDF passes deterministic extraction",
            status="FAIL",
            required=True,
            detail=(f"PDF validation {result.validation} with {len(result.errors)} errors"),
            evidence=evidence,
        )
    return PreflightCheckItem(
        check_id="INPUT_PDF_VERIFIED",
        title="Input quarterly PDF passes deterministic extraction",
        status="PASS",
        required=True,
        detail=(
            f"Verified PDF {identity.announcement_no} {identity.report_period} "
            f"with {len(result.metrics)} metrics"
        ),
        evidence=evidence,
    )


def _check_pg18_ddl_contract() -> PreflightCheckItem:
    sql = "\n".join(POSTGRES_T19_SCHEMA_DDL)
    missing: list[str] = []
    present_tables: list[str] = []
    for table in _T19_TABLES:
        pattern = rf"\bCREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{table}\b"
        if re.search(pattern, sql, re.IGNORECASE) is None:
            missing.append(f"table:{table}")
        else:
            present_tables.append(table)

    shadow_check = re.search(
        r"CHECK\s*\(\s*portfolio_mode\s*=\s*'SHADOW'\s+AND\s+"
        r"execution_mode\s*=\s*'SHADOW'\s+AND\s+approval_path\s*=\s*'HUMAN'\s*\)",
        sql,
        re.IGNORECASE,
    )
    if shadow_check is None:
        missing.append("check:shadow-human-only")

    unique_count = len(re.findall(r"UNIQUE\s*\(\s*run_id\s*,\s*gate\s*\)", sql, re.IGNORECASE))
    if unique_count < 2:
        missing.append("unique:run_id_gate")

    trigger_function = re.search(
        r"CREATE\s+OR\s+REPLACE\s+FUNCTION\s+t19_reject_mutation\s*\(\s*\)"
        r"\s+RETURNS\s+TRIGGER",
        sql,
        re.IGNORECASE,
    )
    if trigger_function is None:
        missing.append("function:t19_reject_mutation")

    trigger_tables: list[str] = []
    for table in _T19_TABLES:
        pattern = (
            r"CREATE\s+(?:OR\s+REPLACE\s+)?TRIGGER\s+\w+\s+"
            r"BEFORE\s+UPDATE\s+OR\s+DELETE\s+ON\s+"
            rf"{table}\b[^;]*?EXECUTE\s+FUNCTION\s+t19_reject_mutation\s*\(\s*\)"
        )
        if re.search(pattern, sql, re.IGNORECASE | re.DOTALL) is None:
            missing.append(f"trigger:{table}")
        else:
            trigger_tables.append(table)

    evidence = {
        "statement_count": len(POSTGRES_T19_SCHEMA_DDL),
        "tables": present_tables,
        "shadow_human_check": shadow_check is not None,
        "unique_run_gate_count": unique_count,
        "trigger_function": trigger_function is not None,
        "append_only_trigger_tables": trigger_tables,
        "missing": missing,
    }
    if missing:
        return PreflightCheckItem(
            check_id="PG18_DDL_CONTRACT",
            title="PostgreSQL 18 schema mirrors T19 append-only tables",
            status="FAIL",
            required=True,
            detail=f"PostgreSQL DDL contract incomplete: {', '.join(missing)}",
            evidence=evidence,
        )
    return PreflightCheckItem(
        check_id="PG18_DDL_CONTRACT",
        title="PostgreSQL 18 schema mirrors T19 append-only tables",
        status="PASS",
        required=True,
        detail="DDL contains three tables, SHADOW/HUMAN check, and append-only triggers",
        evidence=evidence,
    )


def run_t19_prod_preflight(
    *,
    repo_root: Path | None = None,
    migrations_dir: Path | None = None,
    storage_root: Path | None = None,
    db_host: str = DEFAULT_DB_HOST,
    db_port: int = DEFAULT_DB_PORT,
    base_url: str = DEFAULT_BASE_URL,
    model: str = DEFAULT_MODEL,
    probe_live: bool = False,
    probe_timeout_seconds: float = DEFAULT_PROBE_TIMEOUT_SECONDS,
    tdx_root: Path | None = None,
    quote_symbol: str = DEFAULT_QUOTE_SYMBOL,
    pdf_path: Path | None = None,
    magpie_probe: MagpieProbe | None = None,
    quote_probe: QuoteProbe | None = None,
    quote_adapter: QuoteAdapterProtocol | None = None,
    pdf_extractor: PdfExtractor | None = None,
    clock: Callable[[], datetime] | None = None,
) -> T19ProdPreflightReport:
    """Run all read-only checks and never raise for probe failures."""
    effective_repo = (repo_root or _default_repo_root()).resolve()
    versions_dir = (
        migrations_dir if migrations_dir is not None else effective_repo / "migrations" / "versions"
    )
    effective_storage = storage_root if storage_root is not None else DEFAULT_STORAGE_ROOT
    effective_tdx = tdx_root if tdx_root is not None else DEFAULT_TDX_ROOT
    checked_at = (clock or _utc_now)()

    checks = (
        _check_safety_mode_locked(),
        _check_alembic_single_head(versions_dir),
        _check_storage_outside_repo(effective_storage, effective_repo),
        _check_db_host_loopback(db_host, db_port),
        _check_magpie_loopback_health(
            base_url=base_url,
            model=model,
            probe_live=probe_live,
            timeout=probe_timeout_seconds,
            magpie_probe=magpie_probe,
        ),
        _check_market_feed_readiness(
            probe_live=probe_live,
            symbol=quote_symbol,
            tdx_root=effective_tdx,
            timeout=probe_timeout_seconds,
            quote_probe=quote_probe,
            quote_adapter=quote_adapter,
        ),
        _check_input_pdf_verified(pdf_path, pdf_extractor),
        _check_pg18_ddl_contract(),
    )
    pass_count = sum(1 for check in checks if check.status == "PASS")
    warn_count = sum(1 for check in checks if check.status == "WARN")
    fail_count = sum(1 for check in checks if check.status == "FAIL")
    ready = fail_count == 0 and all(check.status == "PASS" for check in checks if check.required)
    return T19ProdPreflightReport(
        checked_at=checked_at,
        ready_for_phase2_pg18=ready,
        pass_count=pass_count,
        warn_count=warn_count,
        fail_count=fail_count,
        checks=checks,
    )
