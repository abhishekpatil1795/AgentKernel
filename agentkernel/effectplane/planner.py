"""Effect-aware DAG validation and irreversible-stage barriers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

from .contracts import EffectClass, EffectContract, OutcomeState


@dataclass(frozen=True)
class EffectNode:
    node_id: str
    contract_id: str
    depends_on: tuple[str, ...] = ()
    stage: int = 0


@dataclass(frozen=True)
class PlanWarning:
    node_id: str
    code: str
    message: str


class PlanValidationError(ValueError):
    pass


def validate_plan(
    nodes: tuple[EffectNode, ...] | list[EffectNode],
    contracts: Mapping[str, EffectContract],
) -> tuple[PlanWarning, ...]:
    by_id = {node.node_id: node for node in nodes}
    if len(by_id) != len(nodes):
        raise PlanValidationError("Duplicate node id")
    for node in nodes:
        if node.contract_id not in contracts:
            raise PlanValidationError(f"Unknown contract for node {node.node_id}")
        if len(set(node.depends_on)) != len(node.depends_on):
            raise PlanValidationError(f"Duplicate dependency for node {node.node_id}")
        if any(dep not in by_id for dep in node.depends_on):
            raise PlanValidationError(f"Unknown dependency for node {node.node_id}")
        contract = contracts[node.contract_id]
        if (
            contract.effect_class == EffectClass.REVERSIBLE_VIA_COMPENSATION
            and not contract.compensate_handler
        ):
            raise PlanValidationError(f"Reversible node {node.node_id} lacks compensate_handler")
        if (
            contract.effect_class == EffectClass.REVERSIBLE_VIA_COMPENSATION
            and not contract.compensation_lookup_handler
        ):
            raise PlanValidationError(
                f"Reversible node {node.node_id} lacks compensation_lookup_handler"
            )
        if (
            contract.effect_class == EffectClass.REVERSIBLE_VIA_COMPENSATION
            and contract.precondition_mode == "none"
        ):
            raise PlanValidationError(
                f"Reversible node {node.node_id} requires an ETag or version precondition"
            )

    pending = {node.node_id: set(node.depends_on) for node in nodes}
    while pending:
        ready = {key for key, deps in pending.items() if not deps}
        if not ready:
            raise PlanValidationError("Effect DAG contains a cycle")
        pending = {key: deps - ready for key, deps in pending.items() if key not in ready}

    return tuple(
        PlanWarning(
            node.node_id,
            "lookup_missing",
            "Non-READ effects without lookup_handler may require escalation when indeterminate",
        )
        for node in nodes
        if contracts[node.contract_id].effect_class != EffectClass.READ
        and not contracts[node.contract_id].lookup_handler
    )


def barrier_allows_dispatch(
    node_id: str,
    nodes: tuple[EffectNode, ...] | list[EffectNode],
    contracts: Mapping[str, EffectContract],
    outcomes: Mapping[str, OutcomeState],
) -> bool:
    by_id = {node.node_id: node for node in nodes}
    if node_id not in by_id:
        raise KeyError(node_id)
    node = by_id[node_id]
    contract = contracts[node.contract_id]
    if contract.effect_class != EffectClass.IRREVERSIBLE:
        return True
    if any(outcomes.get(dep) != OutcomeState.CONFIRMED for dep in node.depends_on):
        return False
    for sibling in nodes:
        if sibling.node_id == node_id or sibling.stage != node.stage:
            continue
        sibling_contract = contracts[sibling.contract_id]
        if sibling_contract.effect_class == EffectClass.READ:
            continue
        if outcomes.get(sibling.node_id) in {
            OutcomeState.INDETERMINATE,
            OutcomeState.PARTIAL_OR_CONFLICT,
        }:
            return False
    return True
