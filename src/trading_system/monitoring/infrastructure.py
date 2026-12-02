"""Monitoring owns observations and semantic dedupe, never business dispatch."""

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import Connection, Engine, text

from trading_system.de.contracts import MarketSnapshotReader
from trading_system.monitoring.application import evaluate
from trading_system.monitoring.contracts import (
    MonitoringSpec,
    ObservationCommand,
    ProducerRegistry,
    digest,
    encoded,
)
from trading_system.platform.cas import IntegrityError
from trading_system.platform.secrets import SecretRedactor
from trading_system.portfolio.contracts import MonitoringStateReader
from trading_system.workflow.contracts import WorkflowConflict


def now(c: Connection) -> datetime:
    return cast(datetime, c.scalar(text("SELECT clock_timestamp()"))).astimezone(UTC)


def checked(row: Any) -> dict[str, Any]:
    body = cast(dict[str, Any], row["content"])
    if digest(body) != row["content_hash"]:
        raise IntegrityError("Monitoring content mismatch")
    return body


class MonitoringStore:
    def __init__(
        self,
        engine: Engine,
        markets: MarketSnapshotReader,
        portfolio: MonitoringStateReader,
        registry: ProducerRegistry,
        redactor: SecretRedactor,
    ) -> None:
        with engine.connect() as c:
            if tuple(c.execute(text("SELECT current_database(),current_user")).one()) != (
                "ai_investment_test",
                "ts_test",
            ):
                raise ValueError("Monitoring TEST database identity mismatch")
        self.engine, self.markets, self.portfolio, self.registry = (
            engine,
            markets,
            portfolio,
            registry,
        )
        self.redactor = redactor

    def rule(self, ref: dict[str, str]) -> MonitoringSpec:
        for rule in self.registry.rules:
            if rule.ref() == ref:
                return rule
        raise ValueError("Unregistered Portfolio Producer declaration")

    def _resolve(
        self, c: Connection, rule: MonitoringSpec, command: ObservationCommand, observed: datetime
    ) -> dict[str, Any]:
        previous = (
            None
            if command.previous is None
            else self.markets.read_snapshot(c, command.previous.model_dump())
        )
        current = (
            None
            if command.current is None
            else self.markets.read_snapshot(c, command.current.model_dump())
        )
        for fact in (previous, current):
            if fact is not None:
                fact["published_at"] = (
                    datetime.fromisoformat(fact["published_at"]).astimezone(UTC).isoformat()
                )
        state = (
            None
            if command.state_ref is None
            else self.portfolio.read(c, command.state_ref.model_dump())
        )
        return {
            "owner": "monitoring",
            "contract_version": "monitoring.observation@1",
            "rule": rule.content(),
            "command": command.model_dump(mode="json"),
            "previous": previous,
            "current": current,
            "state": state,
            "observed_at": observed.isoformat(),
            **evaluate(rule, command, previous, current, state, observed),
        }

    def observe(self, inputs: dict[str, Any]) -> dict[str, Any]:
        command = ObservationCommand.model_validate_json(encoded(inputs))
        rule = self.rule(command.rule_ref)
        with self.engine.begin() as c:
            c.execute(
                text("""INSERT INTO monitoring.rules VALUES (:p,:id,:v,CAST(:c AS jsonb),:h)
            ON CONFLICT DO NOTHING"""),
                {
                    "p": rule.producer,
                    "id": rule.rule_id,
                    "v": rule.version,
                    "c": encoded(rule.content()),
                    "h": digest(rule.content()),
                },
            )
            row = (
                c.execute(
                    text("""SELECT * FROM monitoring.rules
            WHERE producer=:p AND rule_id=:id AND version=:v"""),
                    {
                        "p": rule.producer,
                        "id": rule.rule_id,
                        "v": rule.version,
                    },
                )
                .mappings()
                .one()
            )
            if checked(row) != rule.content():
                raise WorkflowConflict("Producer rule version content conflict")
            if command.state_ref is not None:
                self.portfolio.fence(c, command.state_ref.model_dump())
                self.portfolio.assert_planning_current(c, command.state_ref.model_dump())
            observed = now(c)
            body = self._resolve(c, rule, command, observed)
            if self.redactor.redact(encoded(body)) != encoded(body):
                raise ValueError("Secret material refused")
            observation_id = digest(body)
            c.execute(
                text("""INSERT INTO monitoring.observations VALUES
            (:id,CAST(:v AS jsonb),:h,:now) ON CONFLICT DO NOTHING"""),
                {
                    "id": observation_id,
                    "v": encoded(body),
                    "h": digest(body),
                    "now": observed,
                },
            )
            trigger = None
            if body["transition"] is not None:
                semantic = digest(
                    {
                        "rule_ref": rule.ref(),
                        "portfolio": rule.portfolio_id,
                        "mode": [rule.environment, rule.portfolio_mode],
                        "instrument": rule.instrument,
                        "sessions": body["sessions"],
                        "transition": body["transition"],
                    }
                )
                c.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:id,25))"), {"id": semantic}
                )
                old = (
                    c.execute(
                        text("SELECT * FROM monitoring.triggers WHERE semantic_key=:id"),
                        {"id": semantic},
                    )
                    .mappings()
                    .one_or_none()
                )
                # Observation wall clock is deliberately excluded from semantic identity.
                evidence = {
                    k: body[k]
                    for k in ("rule", "previous", "current", "state", "sessions", "transition")
                }
                if old is not None:
                    prior = checked(old)
                    if prior["evidence"] != evidence:
                        raise WorkflowConflict("Semantic transition frozen evidence conflict")
                    trigger = self.read_in(c, {"object_id": old["id"], "version": "1"})
                else:
                    published = now(c)
                    if published >= rule.expires_at:
                        raise ValueError("Rule expired before Trigger publication")
                    trigger = {
                        "owner": "monitoring",
                        "contract_version": "monitoring.trigger@1",
                        "trigger_ref": {"object_id": semantic, "version": "1"},
                        "rule_ref": rule.ref(),
                        "route_hint": None,
                        "observation_id": observation_id,
                        "evidence": evidence,
                        "published_at": published.isoformat(),
                        "expires_at": rule.content()["expires_at"],
                    }
                    c.execute(
                        text("""INSERT INTO monitoring.triggers VALUES
                    (:id,:id,:obs,CAST(:v AS jsonb),:h,:now)"""),
                        {
                            "id": semantic,
                            "obs": observation_id,
                            "v": encoded(trigger),
                            "h": digest(trigger),
                            "now": datetime.fromisoformat(trigger["published_at"]),
                        },
                    )
            return {"observation": body, "trigger": trigger}

    def read_in(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        body, _ = self.read_trigger_observation(transaction, ref)
        return body

    def read_schedule_evidence(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        trigger, observation = self.read_trigger_observation(transaction, ref)
        return {
            "trigger": trigger,
            "calendar_ref": observation["current"]["snapshot"]["input"]["calendar_ref"],
            "trade_date": observation["sessions"][1],
            "cutoff_at": observation["command"]["cutoff_at"],
            "observed_at": observation["observed_at"],
        }

    def read_trigger_observation(
        self, transaction: object, ref: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return the verified Trigger and its original published Observation."""
        c = cast(Connection, transaction)
        if set(ref) != {"object_id", "version"} or ref["version"] != "1":
            raise ValueError("Exact MonitoringTrigger version required")
        row = (
            c.execute(
                text("SELECT * FROM monitoring.triggers WHERE id=:id"), {"id": ref["object_id"]}
            )
            .mappings()
            .one()
        )
        body = checked(row)
        observation = checked(
            c.execute(
                text("SELECT * FROM monitoring.observations WHERE id=:id"),
                {"id": row["observation_id"]},
            )
            .mappings()
            .one()
        )
        command = ObservationCommand.model_validate_json(encoded(observation["command"]))
        rule = MonitoringSpec.model_validate_json(encoded(observation["rule"]))
        rebuilt = self._resolve(
            c, rule, command, datetime.fromisoformat(observation["observed_at"])
        )
        registered = checked(
            c.execute(
                text("""SELECT * FROM monitoring.rules
        WHERE producer=:p AND rule_id=:id AND version=:v"""),
                {"p": rule.producer, "id": rule.rule_id, "v": rule.version},
            )
            .mappings()
            .one()
        )
        semantic = digest(
            {
                "rule_ref": rule.ref(),
                "portfolio": rule.portfolio_id,
                "mode": [rule.environment, rule.portfolio_mode],
                "instrument": rule.instrument,
                "sessions": rebuilt["sessions"],
                "transition": rebuilt["transition"],
            }
        )
        if (
            rebuilt != observation
            or registered != rule.content()
            or body["trigger_ref"] != ref
            or body["rule_ref"] != rule.ref()
            or body["observation_id"] != row["observation_id"]
            or row["observation_id"] != digest(observation)
            or semantic != row["id"]
            or row["semantic_key"] != semantic
            or body["evidence"]
            != {
                k: rebuilt[k]
                for k in ("rule", "previous", "current", "state", "sessions", "transition")
            }
            or rebuilt["transition"] != "FALSE_TO_TRUE"
            or datetime.fromisoformat(body["published_at"]) != row["published_at"]
            or datetime.fromisoformat(body["published_at"])
            < datetime.fromisoformat(rebuilt["observed_at"])
            or body["expires_at"] != rule.expires_at.isoformat()
        ):
            raise IntegrityError("Monitoring publication provenance mismatch")
        return body, observation

    def eligible(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        trigger = self.read_in(c, ref)
        rule = self.rule(trigger["rule_ref"])
        state_ref = trigger["evidence"]["state"]["state_ref"]
        self.portfolio.fence(c, state_ref)
        self.portfolio.assert_planning_current(c, state_ref)
        actual = now(c)  # after all Portfolio lock waits
        if not datetime.fromisoformat(trigger["published_at"]) <= actual < rule.expires_at:
            raise ValueError("Trigger expired or not yet published")
        return trigger
