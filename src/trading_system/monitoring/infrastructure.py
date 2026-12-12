"""Monitoring owns observations and semantic dedupe, never business dispatch."""

from datetime import UTC, datetime
from typing import Any, Protocol, cast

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


class MonitoringStateHistoryReader(Protocol):
    def read(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]: ...


def _trigger_key(rule: MonitoringSpec, observation: dict[str, Any]) -> str:
    return digest(
        {
            "rule_ref": rule.ref(),
            "portfolio": rule.portfolio_id,
            "mode": [rule.environment, rule.portfolio_mode],
            "instrument": rule.instrument,
            "sessions": observation["sessions"],
            "transition": observation["transition"],
        }
    )


def _trigger_evidence(observation: dict[str, Any]) -> dict[str, Any]:
    return {
        key: observation[key]
        for key in ("rule", "previous", "current", "state", "sessions", "transition")
    }


class MonitoringHistoryReader:
    """Engine-free exact historical reads shared with the production Store."""

    def __init__(
        self, markets: MarketSnapshotReader, portfolio: MonitoringStateHistoryReader
    ) -> None:
        self.markets, self.portfolio = markets, portfolio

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

    def read_trigger_observation(
        self, transaction: object, ref: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return the verified Trigger and its original published Observation."""
        return self._historical_trigger(transaction, ref)

    def read_in(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        body, _ = self._historical_trigger(transaction, ref)
        return body

    def read_schedule_evidence(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        trigger, observation = self._historical_trigger(transaction, ref)
        return {
            "trigger": trigger,
            "calendar_ref": observation["current"]["snapshot"]["input"]["calendar_ref"],
            "trade_date": observation["sessions"][1],
            "cutoff_at": observation["command"]["cutoff_at"],
            "observed_at": observation["observed_at"],
        }

    def read_observation(self, transaction: object, observation_id: str) -> dict[str, Any]:
        body, _ = self._historical_observation(cast(Connection, transaction), observation_id)
        return body

    def read_observation_trigger(
        self, transaction: object, observation_id: str
    ) -> tuple[str, dict[str, Any]] | None:
        observation, rule = self._historical_observation(
            cast(Connection, transaction), observation_id
        )
        if observation["transition"] is None:
            return None
        return _trigger_key(rule, observation), _trigger_evidence(observation)

    def read_rule(self, transaction: object, ref: dict[str, str]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        if set(ref) != {"producer", "rule_id", "version", "content_hash"}:
            raise ValueError("Exact Monitoring rule reference required")
        registered = checked(
            c.execute(
                text("""SELECT * FROM monitoring.rules
        WHERE producer=:p AND rule_id=:id AND version=:v"""),
                {"p": ref["producer"], "id": ref["rule_id"], "v": ref["version"]},
            )
            .mappings()
            .one()
        )
        rule = MonitoringSpec.model_validate_json(encoded(registered))
        if rule.content() != registered or rule.ref() != ref:
            raise IntegrityError("Monitoring rule provenance mismatch")
        return registered

    def _historical_observation(
        self, c: Connection, observation_id: str
    ) -> tuple[dict[str, Any], MonitoringSpec]:
        row = (
            c.execute(
                text("SELECT * FROM monitoring.observations WHERE id=:id"),
                {"id": observation_id},
            )
            .mappings()
            .one()
        )
        observation = checked(row)
        observed_at = datetime.fromisoformat(observation["observed_at"])
        if observation_id != row["content_hash"] or observed_at != row["observed_at"]:
            raise IntegrityError("Monitoring observation identity or time mismatch")
        command = ObservationCommand.model_validate_json(encoded(observation["command"]))
        rule = MonitoringSpec.model_validate_json(encoded(observation["rule"]))
        if command.rule_ref != rule.ref():
            raise IntegrityError("Monitoring command rule differs from its frozen rule")
        rebuilt = self._resolve(c, rule, command, observed_at)
        registered = self.read_rule(c, rule.ref())
        if rebuilt != observation or registered != rule.content():
            raise IntegrityError("Monitoring observation provenance mismatch")
        return observation, rule

    def _historical_trigger(
        self, transaction: object, ref: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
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
        rebuilt, rule = self._historical_observation(c, str(row["observation_id"]))
        semantic = _trigger_key(rule, rebuilt)
        if (
            body["trigger_ref"] != ref
            or body["rule_ref"] != rule.ref()
            or body["observation_id"] != row["observation_id"]
            or semantic != row["id"]
            or row["semantic_key"] != semantic
            or body["evidence"] != _trigger_evidence(rebuilt)
            or rebuilt["transition"] != "FALSE_TO_TRUE"
            or datetime.fromisoformat(body["published_at"]) != row["published_at"]
            or datetime.fromisoformat(body["published_at"])
            < datetime.fromisoformat(rebuilt["observed_at"])
            or body["expires_at"] != rule.expires_at.isoformat()
        ):
            raise IntegrityError("Monitoring publication provenance mismatch")
        return body, rebuilt


class MonitoringStore(MonitoringHistoryReader):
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
        super().__init__(markets, portfolio)
        self.engine, self.registry, self.redactor = engine, registry, redactor
        self.state = portfolio

    def rule(self, ref: dict[str, str]) -> MonitoringSpec:
        for rule in self.registry.rules:
            if rule.ref() == ref:
                return rule
        raise ValueError("Unregistered Portfolio Producer declaration")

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
                self.state.fence(c, command.state_ref.model_dump())
                self.state.assert_planning_current(c, command.state_ref.model_dump())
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
                semantic = _trigger_key(rule, body)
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
                evidence = _trigger_evidence(body)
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

    def eligible(self, transaction: object, ref: dict[str, Any]) -> dict[str, Any]:
        c = cast(Connection, transaction)
        trigger = self.read_in(c, ref)
        rule = self.rule(trigger["rule_ref"])
        state_ref = trigger["evidence"]["state"]["state_ref"]
        self.state.fence(c, state_ref)
        self.state.assert_planning_current(c, state_ref)
        actual = now(c)  # after all Portfolio lock waits
        if not datetime.fromisoformat(trigger["published_at"]) <= actual < rule.expires_at:
            raise ValueError("Trigger expired or not yet published")
        return trigger
