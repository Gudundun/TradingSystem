"""Static import guard, also exercised against deliberately illegal fixtures."""

import ast
import importlib.util
import sys
from pathlib import Path

BUSINESS = frozenset(
    {
        "de",
        "research",
        "thesis",
        "decision",
        "pcr",
        "approval",
        "execution",
        "portfolio",
        "monitoring",
        "workflow",
        "governance",
        "learning",
        "model",
    }
)
PURE_STDLIB = frozenset(
    {
        "__future__",
        "abc",
        "collections",
        "dataclasses",
        "datetime",
        "decimal",
        "enum",
        "fractions",
        "functools",
        "itertools",
        "math",
        "operator",
        "re",
        "statistics",
        "string",
        "typing",
        "uuid",
    }
)
KERNEL_CLASSES = {"Ref", "DeploymentEnvironment", "PortfolioMode", "ExecutionMode"}


def violations(root: Path) -> list[str]:
    errors = []
    for path in root.rglob("*.py"):
        relative = path.relative_to(root)
        parts = relative.with_suffix("").parts
        owner = parts[0] if parts else ""
        domain = "domain" in parts
        kernel = owner == "kernel"
        package = ".".join(("trading_system", *parts[:-1]))
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if owner == "portfolio":
            forbidden = {
                "PortfolioPlan",
                "PlanAction",
                "ActionScope",
                "AuthorizationEnvelope",
                "Approval",
                "ExecutionRequest",
                "Order",
                "Fill",
            }
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id in forbidden:
                    errors.append(f"{relative}: Portfolio cannot create downstream authority")
                if isinstance(node, ast.ClassDef) and node.name in forbidden:
                    errors.append(f"{relative}: Portfolio cannot own downstream authority")
        if owner == "decision":
            forbidden = {"PortfolioPlan", "PlanAction", "ActionScope", "AuthorizationEnvelope"}
            for node in ast.walk(tree):
                if isinstance(node, ast.Name) and node.id in forbidden:
                    errors.append(f"{relative}: Decision cannot create downstream authority")
                if isinstance(node, ast.ClassDef) and node.name in forbidden:
                    errors.append(f"{relative}: Decision cannot own downstream authority")
        if kernel:
            allowed_ids = {
                "StableId",
                "VersionId",
                "SchemaVersion",
                "WorkflowRunId",
                "RequestId",
                "AttemptId",
                "TraceId",
                "CorrelationId",
            }
            for declaration in tree.body:
                if isinstance(declaration, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    errors.append(f"{relative}: unreviewed Kernel function")
                if isinstance(declaration, ast.Assign):
                    if any(
                        not isinstance(t, ast.Name) or t.id not in allowed_ids
                        for t in declaration.targets
                    ):
                        errors.append(f"{relative}: unreviewed Kernel value")
                if isinstance(declaration, ast.AnnAssign):
                    annotated_target = declaration.target
                    if (
                        not isinstance(annotated_target, ast.Name)
                        or annotated_target.id not in allowed_ids
                    ):
                        errors.append(f"{relative}: unreviewed Kernel annotated value")
                if isinstance(declaration, ast.TypeAlias):
                    if declaration.name.id not in allowed_ids:
                        errors.append(f"{relative}: unreviewed Kernel type alias")
        for node in ast.walk(tree):
            imports: list[str] = []
            if isinstance(node, ast.Import):
                imports = [name.name for name in node.names]
            elif isinstance(node, ast.ImportFrom):
                name = "." * node.level + (node.module or "")
                if node.level:
                    name = importlib.util.resolve_name(name, package)
                imports = [name, *(f"{name}.{alias.name}" for alias in node.names)]
            for imported in imports:
                top = imported.split(".")[0]
                if owner in BUSINESS and top in {"importlib", "builtins"}:
                    errors.append(f"{relative}: dynamic import facility {imported}")
                target = imported.split(".")
                if (domain or kernel) and top != "trading_system" and top not in PURE_STDLIB:
                    errors.append(f"{relative}: impure import {imported}")
                if owner in BUSINESS and top not in sys.stdlib_module_names | (
                    {"sqlalchemy"} if "infrastructure" in parts else set()
                ) | ({"pypdf"} if relative.as_posix() == "de/pdf_adapter.py" else set()) | {
                    "trading_system",
                    "pydantic",
                }:
                    errors.append(f"{relative}: external SDK {imported}")
                if top == "trading_system" and len(target) > 1:
                    neighbor = target[1]
                    # T16 permits exactly one read-only Execution port in its new adapter.
                    # T11 and every other downstream dependency retain the original shield.
                    fill_port = (
                        relative.as_posix() == "portfolio/ledger/infrastructure.py"
                        and imported
                        in {
                            "trading_system.execution.contracts",
                            "trading_system.execution.contracts.FillFactReader",
                        }
                    )
                    if (
                        owner == "portfolio"
                        and neighbor in {"pcr", "approval", "execution"}
                        and not fill_port
                    ):
                        errors.append(f"{relative}: T11 cannot access plan/approval/execution")
                    if owner == "decision" and neighbor in {
                        "pcr",
                        "approval",
                        "execution",
                        "portfolio",
                    }:
                        errors.append(f"{relative}: Decision cannot access downstream authority")
                    if (domain or kernel) and neighbor not in {owner, "kernel"}:
                        errors.append(f"{relative}: domain/kernel dependency {imported}")
                    if owner in BUSINESS and neighbor in BUSINESS and neighbor != owner:
                        if len(target) < 3 or target[2] not in {"contracts", "application"}:
                            errors.append(f"{relative}: private neighbor dependency {imported}")
            if isinstance(node, ast.Call) and (domain or kernel or owner in BUSINESS):
                if isinstance(node.func, ast.Name) and node.func.id in {
                    "open",
                    "eval",
                    "exec",
                    "__import__",
                    "getattr",
                }:
                    errors.append(f"{relative}: unsafe dynamic/IO call")
            if kernel and isinstance(node, ast.ClassDef) and node.name not in KERNEL_CLASSES:
                errors.append(f"{relative}: unreviewed Kernel object {node.name}")
    return errors
