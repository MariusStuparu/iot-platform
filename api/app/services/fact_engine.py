from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import structlog
import yaml
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import async_session
from ..models.fact import Fact

logger = structlog.get_logger()

ALLOWED_OPERATORS = {"gt", "lt", "eq", "neq", "any"}


@dataclass(frozen=True, slots=True)
class SourceMeta:
    table: str
    time_column: str
    identity_column: str
    device_id_column: str | None
    allowed_columns: set[str]
    select_columns: list[str]


ALLOWED_SOURCES: dict[str, SourceMeta] = {
    "temp_hour_avg": SourceMeta(
        table="temp_hour_avg",
        time_column="hour",
        identity_column="device_id",
        device_id_column="device_id",
        allowed_columns={"avg_value", "min_value", "max_value", "sample_count"},
        select_columns=[
            "hour", "device_id", "device_name", "room_name",
            "avg_value", "min_value", "max_value", "sample_count",
        ],
    ),
    "exterior_sensors": SourceMeta(
        table="exterior_sensors",
        time_column="hour",
        identity_column="device_id",
        device_id_column="device_id",
        allowed_columns={"avg_value", "min_value", "max_value", "sample_count", "device_type", "bool_true_count"},
        select_columns=[
            "hour", "device_id", "device_name", "device_type",
            "avg_value", "min_value", "max_value", "sample_count", "bool_true_count",
        ],
    ),
    "motion_hourly": SourceMeta(
        table="motion_hourly",
        time_column="hour",
        identity_column="device_id",
        device_id_column="device_id",
        allowed_columns={"sample_count"},
        select_columns=["hour", "device_id", "device_name", "room_name", "sample_count"],
    ),
    "hue_lights_hourly": SourceMeta(
        table="hue_lights_hourly",
        time_column="hour",
        identity_column="device_id",
        device_id_column="device_id",
        allowed_columns={
            "on_count", "off_count", "avg_brightness", "max_brightness", "sample_count",
        },
        select_columns=[
            "hour", "device_id", "device_name", "room_name",
            "on_count", "off_count", "avg_brightness", "max_brightness", "sample_count",
        ],
    ),
    "batteries_drain": SourceMeta(
        table="batteries_drain",
        time_column="day",
        identity_column="device_id",
        device_id_column="device_id",
        allowed_columns={"avg_value", "daily_drain", "room_name", "sample_count"},
        select_columns=[
            "day", "device_id", "device_name", "room_name",
            "avg_value", "daily_drain", "sample_count",
        ],
    ),
    "ingestion_errors": SourceMeta(
        table="ingestion_errors",
        time_column="time",
        identity_column="id",
        device_id_column=None,
        allowed_columns={"id", "source", "error"},
        select_columns=["id", "time", "source", "raw_payload", "error"],
    ),
    "sensor_readings": SourceMeta(
        table="sensor_readings",
        time_column="time",
        identity_column="device_id",
        device_id_column="device_id",
        allowed_columns={"value_num", "value_text", "property"},
        select_columns=["time", "device_id", "property", "value_num", "value_text", "unit"],
    ),
}


class RuleCondition:
    def __init__(self, data: dict[str, Any]) -> None:
        self.column: str = data.get("column", "")
        self.operator: str = data.get("operator", "gt")
        self.threshold: float | str | bool | None = data.get("threshold")

        if self.operator not in ALLOWED_OPERATORS:
            raise ValueError(f"Invalid operator: {self.operator}")

    def to_sql_fragment(self) -> tuple[str, dict[str, Any]]:
        if self.operator == "any":
            return "TRUE", {}
        op_map = {"gt": ">", "lt": "<", "eq": "=", "neq": "!="}
        return f"{self.column} {op_map[self.operator]} :threshold", {
            "threshold": self.threshold,
        }


class Rule:
    def __init__(self, data: dict[str, Any]) -> None:
        self.name: str = data["name"]
        self.fact_type: str = data["fact_type"]
        self.source: str = data["source"]

        if self.source not in ALLOWED_SOURCES:
            raise ValueError(f"Invalid source: {self.source}")

        self.source_meta: SourceMeta = ALLOWED_SOURCES[self.source]
        self.lookback_seconds: int = data.get("lookback_seconds", 3600)
        self.description_template: str = data.get("description", "")
        self.condition = RuleCondition(data.get("condition", {}))
        self.cooldown_seconds: int = data.get("cooldown_seconds", 300)
        self.filter: dict[str, str] = data.get("filter", {})
        self.exclude: dict[str, str] = data.get("exclude", {})
        self._last_fired: dict[int | str, datetime] = {}

        if (
            self.condition.operator != "any"
            and self.condition.column
            and self.condition.column not in self.source_meta.allowed_columns
        ):
            raise ValueError(
                f"Column '{self.condition.column}' not allowed for source "
                f"'{self.source}'. Allowed: {self.source_meta.allowed_columns}"
            )

        valid_filter_columns = self.source_meta.allowed_columns | set(self.source_meta.select_columns)
        for col in self.filter:
            if col not in valid_filter_columns:
                raise ValueError(
                    f"Filter column '{col}' not valid for source "
                    f"'{self.source}'. Valid: {valid_filter_columns}"
                )
        for col in self.exclude:
            if col not in valid_filter_columns:
                raise ValueError(
                    f"Exclude column '{col}' not valid for source "
                    f"'{self.source}'. Valid: {valid_filter_columns}"
                )

    def is_cooled_down(self, identity: int | str, now: datetime) -> bool:
        last = self._last_fired.get(identity)
        if last is None:
            return True
        return (now - last).total_seconds() >= self.cooldown_seconds

    def record_fired(self, identity: int | str, now: datetime) -> None:
        self._last_fired[identity] = now


def _serialize(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.isoformat()
    return v


class FactEngine:
    def __init__(self, rules_file: str) -> None:
        self.rules_file = rules_file
        self.rules: list[Rule] = []
        self._file_mtime: float = 0
        self._load_rules()

    def _load_rules(self) -> None:
        try:
            mtime = os.path.getmtime(self.rules_file)
            if mtime == self._file_mtime and self.rules:
                return
            with open(self.rules_file) as f:
                data = yaml.safe_load(f)
            new_rules = [Rule(r) for r in data.get("rules", [])]
            self.rules = new_rules
            self._file_mtime = mtime
            logger.info("rules_loaded", count=len(self.rules), file=self.rules_file)
        except FileNotFoundError:
            logger.warning("rules_file_not_found", file=self.rules_file)
        except Exception as exc:
            logger.error("rules_load_error", error=str(exc))

    async def evaluate(self) -> None:
        self._load_rules()

        if not self.rules:
            return

        now = datetime.now(timezone.utc)

        async with async_session() as db:
            for rule in self.rules:
                try:
                    await self._evaluate_rule(db, rule, now)
                except Exception as exc:
                    logger.error(
                        "rule_evaluation_error", rule=rule.name, error=str(exc),
                    )
                    await db.rollback()

    async def _evaluate_rule(
        self,
        db: AsyncSession,
        rule: Rule,
        now: datetime,
    ) -> None:
        meta = rule.source_meta
        since = now - timedelta(seconds=rule.lookback_seconds)

        columns_sql = ", ".join(meta.select_columns)

        threshold_fragment, threshold_params = rule.condition.to_sql_fragment()
        params: dict[str, Any] = {"since": since}
        params.update(threshold_params)

        where_clauses = [f"{meta.time_column} >= :since", threshold_fragment]

        for col, val in rule.filter.items():
            param_name = f"filter_{col}"
            where_clauses.append(f"{col} = :{param_name}")
            params[param_name] = val

        for col, val in rule.exclude.items():
            param_name = f"exclude_{col}"
            where_clauses.append(f"{col} != :{param_name}")
            params[param_name] = val

        where_sql = " AND ".join(where_clauses)

        query = text(f"SELECT {columns_sql} FROM {meta.table} WHERE {where_sql}")
        result = await db.execute(query, params)
        rows = result.fetchall()

        for row in rows:
            row_dict = dict(zip(meta.select_columns, row))
            identity = row_dict[meta.identity_column]

            if not rule.is_cooled_down(identity, now):
                continue

            # Skip rows with None in any template field — indicates
            # incomplete data (e.g. NULL value_num from REST fallback).
            try:
                description = rule.description_template.format(**row_dict)
            except (TypeError, ValueError, KeyError):
                continue

            device_id = (
                row_dict.get(meta.device_id_column) if meta.device_id_column else None
            )

            fact = Fact(
                time=now,
                device_id=device_id,
                fact_type=rule.fact_type,
                description=description,
                metadata_={
                    "rule": rule.name,
                    **{k: _serialize(v) for k, v in row_dict.items()},
                },
            )
            db.add(fact)
            rule.record_fired(identity, now)
            logger.info("fact_created", fact_type=rule.fact_type, identity=identity)

        await db.commit()