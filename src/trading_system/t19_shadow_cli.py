"""CLI handler for T19 PROD+SHADOW+HUMAN four-gate golden run commands."""

from __future__ import annotations

import argparse
import json
from decimal import Decimal
from pathlib import Path
from typing import Literal, cast

from trading_system.model.openai_adapter import OpenAICompatibleConfig
from trading_system.platform.cas import LocalCAS
from trading_system.platform.config import load_settings
from trading_system.t19_shadow.contracts import GateName, GateVerdict
from trading_system.t19_shadow.engine import T19ShadowEngine
from trading_system.t19_shadow.governance_plan import TradeAction
from trading_system.t19_shadow.preflight import run_t19_prod_preflight
from trading_system.t19_shadow.store import T19ShadowStore


def _build_engine(args: argparse.Namespace) -> T19ShadowEngine:
    if args.storage_root:
        settings = load_settings(storage_root=Path(str(args.storage_root)))
    else:
        settings = load_settings()
    env_value: Literal["PROD", "TEST", "DEV"] = settings.environment.value
    store_root = settings.storage_path / "t19_shadow"
    store = T19ShadowStore(
        store_root / "t19_shadow.sqlite",
        LocalCAS(settings.storage_path / "objects"),
    )
    return T19ShadowEngine(store, environment=env_value)


def t19_shadow_command(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    try:
        if args.command == "t19-prod-preflight":
            if args.llm_base_url and args.llm_model:
                base_url = str(args.llm_base_url)
                model_name = str(args.llm_model)
            else:
                base_cfg = OpenAICompatibleConfig.from_env()
                base_url = str(args.llm_base_url) if args.llm_base_url else base_cfg.base_url
                model_name = str(args.llm_model) if args.llm_model else base_cfg.model
            db_port = args.port if args.port is not None else 55432
            report = run_t19_prod_preflight(
                storage_root=Path(str(args.storage_root)) if args.storage_root else None,
                db_host=args.db_host if args.db_host is not None else "127.0.0.1",
                db_port=db_port,
                base_url=base_url,
                model=model_name,
                probe_live=bool(args.probe_live),
                tdx_root=Path(str(args.tdx_dir)) if args.tdx_dir else None,
                quote_symbol=args.symbol or "002594.SZ",
                pdf_path=Path(str(args.pdf)) if args.pdf else None,
            )
            print(
                json.dumps(
                    {"ok": report.fail_count == 0, "report": report.model_dump(mode="json")},
                    ensure_ascii=False,
                )
            )
            return 0 if report.fail_count == 0 else 2

        engine = _build_engine(args)
        if args.command == "t19-shadow-start":
            if not args.pdf:
                parser.error("t19-shadow-start requires --pdf")
            symbol = args.symbol or "002594.SZ"
            initial_cash = Decimal(args.initial_cash) if args.initial_cash else Decimal("200000.00")
            price = Decimal(args.price) if args.price else None
            snapshot = engine.start_run(
                Path(args.pdf),
                symbol=symbol,
                initial_cash_cny=initial_cash,
                market_price_cny=price,
                market_price_date=args.price_date,
            )
            print(
                json.dumps(
                    {"ok": True, "run": snapshot.model_dump(mode="json")}, ensure_ascii=False
                )
            )
            return 0

        if args.command == "t19-shadow-list":
            runs = engine.store.list_runs(limit=args.limit or 50)
            print(
                json.dumps(
                    {"ok": True, "runs": [r.model_dump(mode="json") for r in runs]},
                    ensure_ascii=False,
                )
            )
            return 0

        if args.command == "t19-shadow-status":
            if not args.run_id:
                parser.error("t19-shadow-status requires --run-id")
            snapshot = engine.store.get_run(args.run_id)
            print(
                json.dumps(
                    {"ok": True, "run": snapshot.model_dump(mode="json")}, ensure_ascii=False
                )
            )
            return 0

        if args.command == "t19-shadow-gate":
            if not args.run_id or not args.gate or not args.verdict or not args.reviewer:
                parser.error("t19-shadow-gate requires --run-id, --gate, --verdict, and --reviewer")
            llm_cfg: OpenAICompatibleConfig | None = None
            if args.gate == "GATE_1_EVIDENCE" and args.verdict == "APPROVE":
                base_cfg = OpenAICompatibleConfig.from_env()
                llm_cfg = OpenAICompatibleConfig(
                    base_url=args.llm_base_url or base_cfg.base_url,
                    model=args.llm_model or base_cfg.model,
                    provider_name=base_cfg.provider_name,
                    timeout_seconds=base_cfg.timeout_seconds,
                    allow_remote=base_cfg.allow_remote,
                    api_key_env=base_cfg.api_key_env,
                )
            override_action = (
                cast(TradeAction, args.override_action) if args.override_action else None
            )
            snapshot = engine.submit_gate_decision(
                args.run_id,
                gate=cast(GateName, args.gate),
                verdict=cast(GateVerdict, args.verdict),
                reviewer=args.reviewer,
                notes=args.notes or "",
                llm_config=llm_cfg,
                override_action=override_action,
                override_shares=args.override_shares,
            )
            print(
                json.dumps(
                    {"ok": True, "run": snapshot.model_dump(mode="json")}, ensure_ascii=False
                )
            )
            return 0

        parser.error(f"Unknown T19 shadow command: {args.command}")
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "failure_category": type(exc).__name__,
                    "message": str(exc),
                },
                ensure_ascii=False,
            )
        )
        return 1
    return 1
