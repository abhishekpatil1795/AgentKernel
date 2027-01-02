"""Pure EffectPlane transition and retry policy."""

from __future__ import annotations

from datetime import datetime

from .contracts import DispatchPhase, EffectContract, OutcomeState

_PHASE_EDGES: dict[DispatchPhase, frozenset[DispatchPhase]] = {
    DispatchPhase.PLANNED: frozenset(
        {
            DispatchPhase.AWAITING_APPROVAL,
            DispatchPhase.DISPATCHED,
            DispatchPhase.FINALIZED,
        }
    ),
    DispatchPhase.AWAITING_APPROVAL: frozenset({DispatchPhase.DISPATCHED, DispatchPhase.FINALIZED}),
    DispatchPhase.DISPATCHED: frozenset(
        {
            DispatchPhase.RECONCILING,
            DispatchPhase.COMPENSATING,
            DispatchPhase.ESCALATED,
            DispatchPhase.FINALIZED,
        }
    ),
    DispatchPhase.RECONCILING: frozenset(
        {
            DispatchPhase.DISPATCHED,
            DispatchPhase.RECONCILING,
            DispatchPhase.COMPENSATING,
            DispatchPhase.ESCALATED,
            DispatchPhase.FINALIZED,
        }
    ),
    DispatchPhase.COMPENSATING: frozenset(
        {
            DispatchPhase.COMPENSATING,
            DispatchPhase.RECONCILING,
            DispatchPhase.ESCALATED,
            DispatchPhase.FINALIZED,
        }
    ),
    DispatchPhase.ESCALATED: frozenset(
        {DispatchPhase.RECONCILING, DispatchPhase.COMPENSATING, DispatchPhase.FINALIZED}
    ),
    DispatchPhase.FINALIZED: frozenset(),
}
_OUTCOME_EDGES: dict[OutcomeState, frozenset[OutcomeState]] = {
    OutcomeState.NOT_DISPATCHED: frozenset(
        {
            OutcomeState.NOT_DISPATCHED,
            OutcomeState.REJECTED_NO_EFFECT,
            OutcomeState.INDETERMINATE,
        }
    ),
    OutcomeState.REJECTED_NO_EFFECT: frozenset({OutcomeState.REJECTED_NO_EFFECT}),
    OutcomeState.INDETERMINATE: frozenset(
        {
            OutcomeState.INDETERMINATE,
            OutcomeState.REJECTED_NO_EFFECT,
            OutcomeState.CONFIRMED,
            OutcomeState.PARTIAL_OR_CONFLICT,
        }
    ),
    OutcomeState.CONFIRMED: frozenset({OutcomeState.CONFIRMED}),
    OutcomeState.PARTIAL_OR_CONFLICT: frozenset(
        {
            OutcomeState.PARTIAL_OR_CONFLICT,
            OutcomeState.REJECTED_NO_EFFECT,
            OutcomeState.CONFIRMED,
        }
    ),
}


def validate_transition(
    current_phase: DispatchPhase,
    current_outcome: OutcomeState,
    next_phase: DispatchPhase,
    next_outcome: OutcomeState,
) -> None:
    """Raise ValueError when a phase/outcome pair attempts an illegal move."""
    try:
        current_phase = DispatchPhase(current_phase)
        current_outcome = OutcomeState(current_outcome)
        next_phase = DispatchPhase(next_phase)
        next_outcome = OutcomeState(next_outcome)
    except ValueError as exc:
        raise ValueError("Unknown EffectPlane phase or outcome") from exc

    if next_phase != current_phase and next_phase not in _PHASE_EDGES[current_phase]:
        raise ValueError(f"Illegal dispatch phase transition: {current_phase} -> {next_phase}")
    if next_outcome not in _OUTCOME_EDGES[current_outcome]:
        raise ValueError(f"Illegal outcome transition: {current_outcome} -> {next_outcome}")
    if current_phase == DispatchPhase.FINALIZED:
        raise ValueError("FINALIZED is terminal")
    if (
        current_phase
        in {
            DispatchPhase.DISPATCHED,
            DispatchPhase.RECONCILING,
            DispatchPhase.COMPENSATING,
        }
        and next_outcome == OutcomeState.NOT_DISPATCHED
    ):
        raise ValueError("A dispatched intent cannot retain NOT_DISPATCHED outcome")
    if (
        next_phase
        in {
            DispatchPhase.DISPATCHED,
            DispatchPhase.RECONCILING,
            DispatchPhase.COMPENSATING,
        }
        and next_outcome == OutcomeState.NOT_DISPATCHED
    ):
        raise ValueError(f"{next_phase} requires an outcome that crossed the dispatch boundary")
    if next_phase == DispatchPhase.FINALIZED and next_outcome == OutcomeState.INDETERMINATE:
        raise ValueError("An indeterminate intent must reconcile or escalate before finalization")


def can_retry_blind(
    contract: EffectContract,
    now: datetime,
    idempotency_expires_at: datetime | None,
) -> bool:
    """Return whether a retry is inside the provider's safe key horizon."""
    if not contract.supports_idempotency_key or idempotency_expires_at is None:
        return False
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if idempotency_expires_at.tzinfo is None or idempotency_expires_at.utcoffset() is None:
        raise ValueError("idempotency_expires_at must be timezone-aware")
    deadline = idempotency_expires_at.timestamp() - contract.clock_skew_margin_seconds
    return now.timestamp() < deadline


def must_reconcile(
    outcome: OutcomeState,
    contract: EffectContract,
    now: datetime,
    idempotency_expires_at: datetime | None,
) -> bool:
    return outcome == OutcomeState.INDETERMINATE and not can_retry_blind(
        contract, now, idempotency_expires_at
    )


def can_compensate(
    contract: EffectContract,
    outcome: OutcomeState,
    *,
    live_precondition_matches: bool | None,
) -> bool:
    if (
        contract.effect_class.value != "REVERSIBLE_VIA_COMPENSATION"
        or not contract.compensate_handler
    ):
        return False
    if outcome != OutcomeState.CONFIRMED:
        return False
    if contract.precondition_mode == "none":
        return False
    return live_precondition_matches is True
