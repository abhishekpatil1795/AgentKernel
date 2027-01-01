"""Offline, deterministic OpenAPI contract drafter. It never activates contracts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ..contracts import EffectClass, EffectContract


@dataclass(frozen=True)
class DraftContract:
    contract: EffectContract
    status: str = "draft"
    source_operation_id: str = ""
    warnings: tuple[str, ...] = ()


def draft_openapi_contracts(
    document: Mapping[str, Any], *, contract_prefix: str = "openapi", version: int = 1
) -> tuple[DraftContract, ...]:
    """Draft contracts only from explicit vendor extensions in an OpenAPI document.

    Each operation must declare `x-effectplane-class`; optional extensions are
    `x-effectplane-lookup`, `x-effectplane-compensate`, `x-effectplane-compensation-lookup`,
    `x-effectplane-idempotency-ttl`, and `x-effectplane-precondition`.
    """
    if not isinstance(document, Mapping) or not isinstance(document.get("paths"), Mapping):
        raise ValueError("OpenAPI document must contain a paths object")
    drafts: list[DraftContract] = []
    for path, path_item in sorted(document["paths"].items()):
        if not isinstance(path_item, Mapping):
            continue
        for method, operation in sorted(path_item.items()):
            if method.lower() not in {
                "get",
                "post",
                "put",
                "patch",
                "delete",
            } or not isinstance(operation, Mapping):
                continue
            effect = operation.get("x-effectplane-class")
            if effect is None:
                continue
            operation_id = operation.get("operationId")
            if not isinstance(operation_id, str) or not operation_id:
                raise ValueError(f"Effect operation {method.upper()} {path} requires operationId")
            try:
                effect_class = EffectClass(effect)
            except ValueError as exc:
                raise ValueError(f"Unsupported EffectPlane class on {operation_id}") from exc
            ttl = int(operation.get("x-effectplane-idempotency-ttl", 0))
            contract = EffectContract(
                contract_id=f"{contract_prefix}.{operation_id}",
                version=version,
                tool_name=operation_id,
                effect_class=effect_class,
                supports_idempotency_key=ttl > 0,
                idempotency_ttl_seconds=ttl,
                lookup_handler=operation.get("x-effectplane-lookup"),
                compensate_handler=operation.get("x-effectplane-compensate"),
                compensation_lookup_handler=operation.get("x-effectplane-compensation-lookup"),
                precondition_mode=operation.get("x-effectplane-precondition", "none"),
            )
            warnings = (
                ()
                if effect_class == EffectClass.READ or contract.lookup_handler
                else ("No authoritative lookup handler is declared",)
            )
            drafts.append(
                DraftContract(
                    contract=contract,
                    source_operation_id=operation_id,
                    warnings=warnings,
                )
            )
    return tuple(drafts)
