from pathlib import Path

import pytest

from tests.architecture_guard import BUSINESS, violations

ROOT = Path(__file__).resolve().parents[1] / "src" / "trading_system"


def test_repository_boundaries() -> None:
    assert violations(ROOT) == []
    assert all((ROOT / module / "__init__.py").exists() for module in BUSINESS)


@pytest.mark.parametrize(
    ("path", "source"),
    [
        ("research/domain/bad.py", "from sqlalchemy import Column"),
        ("research/domain/bad.py", "from pathlib import Path"),
        ("research/domain/bad.py", "import socket"),
        ("research/domain/bad.py", "open('file')"),
        ("research/domain/bad.py", "from ...platform import database"),
        ("research/application/bad.py", "import openai"),
        ("workflow/application/bad.py", "from sqlalchemy import text"),
        ("research/application/bad.py", "from trading_system.de.infrastructure import repo"),
        ("research/application/bad.py", "from ...de import infrastructure"),
        ("research/application/bad.py", "from trading_system.de.domain import entity"),
        ("kernel/bad.py", "class PortfolioPlan: pass"),
        ("kernel/bad.py", "PortfolioPlan = dict"),
        ("kernel/bad.py", "PortfolioPlan: type = dict"),
        ("kernel/bad.py", "type PortfolioPlan = dict[str, str]"),
        ("research/application/bad.py", "import importlib; importlib.import_module('openai')"),
        ("kernel/bad.py", "from trading_system.research import contracts"),
        ("decision/bad.py", "from trading_system.pcr.contracts import PortfolioPlan"),
        ("decision/bad.py", "from trading_system.execution.application import execute"),
        ("decision/bad.py", "from trading_system.portfolio.contracts import State"),
        ("decision/bad.py", "from trading_system.approval.application import approve"),
        ("decision/bad.py", "class PortfolioPlan: pass"),
        ("decision/bad.py", "PlanAction = dict"),
        ("portfolio/bad.py", "class PortfolioPlan: pass"),
        ("portfolio/bad.py", "Order = dict"),
        ("portfolio/bad.py", "from trading_system.pcr.application import plan"),
        ("portfolio/bad.py", "from trading_system.approval.contracts import Envelope"),
        ("portfolio/bad.py", "from trading_system.execution.application import execute"),
        (
            "portfolio/ledger/infrastructure.py",
            "from trading_system.execution.infrastructure import execute",
        ),
        (
            "portfolio/ledger/infrastructure.py",
            "from trading_system.execution.contracts import Order",
        ),
    ],
)
def test_guard_rejects_illegal_fixtures(tmp_path: Path, path: str, source: str) -> None:
    file = tmp_path / path
    file.parent.mkdir(parents=True)
    file.write_text(source, encoding="utf-8")
    assert violations(tmp_path)


def test_public_contract_allowed(tmp_path: Path) -> None:
    file = tmp_path / "research" / "application" / "legal.py"
    file.parent.mkdir(parents=True)
    file.write_text("from trading_system.de.contracts import Ref", encoding="utf-8")
    assert violations(tmp_path) == []


def test_orm_allowed_only_in_infrastructure(tmp_path: Path) -> None:
    file = tmp_path / "workflow" / "infrastructure.py"
    file.parent.mkdir(parents=True)
    file.write_text("from sqlalchemy import text", encoding="utf-8")
    assert violations(tmp_path) == []


def test_t16_exact_read_only_fill_port_does_not_relax_t11(tmp_path: Path) -> None:
    path = tmp_path / "portfolio" / "ledger" / "infrastructure.py"
    path.parent.mkdir(parents=True)
    path.write_text(
        "from trading_system.execution.contracts import FillFactReader", encoding="utf-8"
    )
    assert violations(tmp_path) == []
    original = tmp_path / "portfolio" / "infrastructure.py"
    original.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    assert violations(tmp_path)
