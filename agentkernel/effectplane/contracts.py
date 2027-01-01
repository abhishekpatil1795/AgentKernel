"""Immutable Effect Contracts and canonical approval-digest primitives."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime, timezone
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EffectClass(StrEnum):
    READ = "READ"
    LOCAL_TX = "LOCAL_TX"
    IDEMPOTENT_WRITE = "IDEMPOTENT_WRITE"
    REVERSIBLE_VIA_COMPENSATION = "REVERSIBLE_VIA_COMPENSATION"
    IRREVERSIBLE = "IRREVERSIBLE"


class OutcomeState(StrEnum):
    NOT_DISPATCHED = "NOT_DISPATCHED"
    REJECTED_NO_EFFECT = "REJECTED_NO_EFFECT"
    INDETERMINATE = "INDETERMINATE"
    CONFIRMED = "CONFIRMED"
    PARTIAL_OR_CONFLICT = "PARTIAL_OR_CONFLICT"


class DispatchPhase(StrEnum):
    PLANNED = "PLANNED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    DISPATCHED = "DISPATCHED"
    RECONCILING = "RECONCILING"
    COMPENSATING = "COMPENSATING"
    ESCALATED = "ESCALATED"
    FINALIZED = "FINALIZED"


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EffectContract(StrictModel):
    contract_id: str = Field(min_length=1, max_length=160)
    version: int = Field(ge=1)
    tool_name: str = Field(min_length=1, max_length=160)
    effect_class: EffectClass
    supports_idempotency_key: bool = False
    idempotency_ttl_seconds: int = Field(default=0, ge=0)
    clock_skew_margin_seconds: int = Field(default=0, ge=0)
    requires_pre_approval: bool = False
    lookup_handler: str | None = Field(default=None, min_length=1, max_length=200)
    compensate_handler: str | None = Field(default=None, min_length=1, max_length=200)
    compensation_lookup_handler: str | None = Field(default=None, min_length=1, max_length=200)
    precondition_mode: str = Field(default="none", pattern=r"^(none|etag|version)$")
    max_reconcile_attempts: int = Field(default=8, ge=0, le=1000)

    @model_validator(mode="after")
    def validate_idempotency(self) -> "EffectContract":
        if self.supports_idempotency_key and self.idempotency_ttl_seconds <= 0:
            raise ValueError("Idempotent contracts require a positive idempotency TTL")
        if not self.supports_idempotency_key and self.idempotency_ttl_seconds:
            raise ValueError("A non-idempotent contract cannot declare an idempotency TTL")
        return self


class ContractRegistry:
    """Read-only mapping keyed by (contract_id, version)."""

    def __init__(self, contracts: list[EffectContract] | tuple[EffectContract, ...]):
        by_key: dict[tuple[str, int], EffectContract] = {}
        tools: set[str] = set()
        for contract in contracts:
            key = (contract.contract_id, contract.version)
            if key in by_key:
                raise ValueError(f"Duplicate contract version: {key[0]} v{key[1]}")
            if contract.tool_name in tools:
                raise ValueError(f"Duplicate tool contract: {contract.tool_name}")
            by_key[key] = contract
            tools.add(contract.tool_name)
        self._contracts: Mapping[tuple[str, int], EffectContract] = MappingProxyType(by_key)

    def get(self, contract_id: str, version: int) -> EffectContract:
        try:
            return self._contracts[(contract_id, version)]
        except KeyError as exc:
            raise KeyError(f"Unknown Effect Contract {contract_id} v{version}") from exc

    def for_tool(self, tool_name: str) -> EffectContract:
        for contract in self._contracts.values():
            if contract.tool_name == tool_name:
                return contract
        raise KeyError(f"No Effect Contract registered for tool {tool_name}")

    def __iter__(self):
        return iter(self._contracts.values())

    def __len__(self) -> int:
        return len(self._contracts)

    @classmethod
    def load(
        cls, source: str | Path | Mapping[str, Any] | list[Mapping[str, Any]]
    ) -> "ContractRegistry":
        if isinstance(source, (str, Path)):
            data = json.loads(Path(source).read_text(encoding="utf-8"))
        else:
            data = source
        if isinstance(data, Mapping):
            data = data.get("contracts")
        if not isinstance(data, list):
            raise ValueError("Contract registry must contain a contracts list")
        return cls(tuple(EffectContract.model_validate(item) for item in data))


def canonical_json(value: Any) -> str:
    """Serialize JSON deterministically, normalizing numeric and UTC values."""
    return _canonical(value)


def _canonical(value: Any) -> str:
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        if re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})", value
        ):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            value = (
                parsed.astimezone(timezone.utc)
                .isoformat(timespec="microseconds")
                .replace("+00:00", "Z")
            )
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Canonical timestamps must be timezone-aware")
        stamp = (
            value.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        )
        return json.dumps(stamp, ensure_ascii=False)
    if isinstance(value, date):
        return json.dumps(value.isoformat(), ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (float, Decimal)):
        number = Decimal(str(value))
        if not number.is_finite() or (isinstance(value, float) and not math.isfinite(value)):
            raise ValueError("Canonical JSON does not allow non-finite numbers")
        if number == 0:
            return "0"
        normalized = format(number.normalize(), "f")
        if "." in normalized:
            normalized = normalized.rstrip("0").rstrip(".")
        return normalized
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_canonical(item) for item in value) + "]"
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise TypeError("Canonical JSON object keys must be strings")
        return (
            "{"
            + ",".join(
                json.dumps(key, ensure_ascii=False) + ":" + _canonical(value[key])
                for key in sorted(value)
            )
            + "}"
        )
    raise TypeError(f"Unsupported canonical JSON value: {type(value).__name__}")


def canonical_payload_sha256(
    tenant_id: str,
    contract_id: str,
    contract_version: int,
    tool_name: str,
    target_resource_id: str,
    canonical_args: Mapping[str, Any],
) -> str:
    payload = {
        "tenant_id": tenant_id,
        "contract_id": contract_id,
        "contract_version": contract_version,
        "tool_name": tool_name,
        "target_resource_id": target_resource_id,
        "canonical_args": canonical_args,
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def workflow_target_resource_id(
    canonical_args: Mapping[str, Any], run_id: str, node_id: str
) -> str:
    """Select a stable target identifier from validated tool arguments."""
    for key in ("target_resource_id", "resource_id", "reference", "id"):
        value = canonical_args.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value):
            return str(value)
    return f"{run_id}/{node_id}"
