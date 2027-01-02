"""Transactional execution kernel and policy boundary.

The only side-effecting tool is a simulated ledger INSERT performed in the same
transaction as fenced completion. No arbitrary network, shell or code execution.
"""

from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from . import agents
from .auth import Principal, owner
from .contracts import ARG_TYPES, COST, Agent, RunRequest, Workflow
from .postgres import PostgresStore
from .store import DomainError, Store, audit, canonical, hash_, id_, row, rows

TERMINAL = {"COMPLETED", "FAILED", "CANCELLED"}
MAX_ATTEMPTS = 3
APPROVAL_TTL = 900


def decoded(r: dict, fields: tuple[str, ...]) -> dict:
    for f in fields:
        if r.get(f) is not None:
            r[f] = json.loads(r[f])
    return r


def create_agent(s: Store | PostgresStore, p: Principal, data: Agent) -> dict:
    owner(p)
    with s.tx() as db:
        if (
            getattr(s, "hosted", False)
            and db.execute(
                "SELECT count(*) FROM agents WHERE tenant_id=?", (p.tenant_id,)
            ).fetchone()[0]
            >= 50
        ):
            raise DomainError(429, "Hosted demo agent limit reached")
        version = db.execute(
            "SELECT coalesce(max(version),0)+1 FROM agents WHERE tenant_id=? AND name=?",
            (p.tenant_id, data.name),
        ).fetchone()[0]
        a = {"id": id_(), "version": version, **data.model_dump()}
        db.execute(
            "INSERT INTO agents VALUES(?,?,?,?,?,?)",
            (
                p.tenant_id,
                a["id"],
                a["name"],
                version,
                canonical(a["capabilities"]),
                canonical(a["providers"]),
            ),
        )
        audit(
            db,
            p.tenant_id,
            "agent.created",
            actor=p.user_id,
            agent_id=a["id"],
            version=version,
        )
        return a


def create_workflow(s: Store | PostgresStore, p: Principal, data: Workflow) -> dict:
    owner(p)
    with s.tx() as db:
        if (
            getattr(s, "hosted", False)
            and db.execute(
                "SELECT count(*) FROM workflows WHERE tenant_id=?", (p.tenant_id,)
            ).fetchone()[0]
            >= 50
        ):
            raise DomainError(429, "Hosted demo workflow limit reached")
        row(
            db,
            "SELECT id FROM agents WHERE tenant_id=? AND id=?",
            (p.tenant_id, data.agent_id),
        )
        version = db.execute(
            "SELECT coalesce(max(version),0)+1 FROM workflows WHERE tenant_id=? AND name=?",
            (p.tenant_id, data.name),
        ).fetchone()[0]
        w = {"id": id_(), "version": version, **data.model_dump()}
        db.execute(
            "INSERT INTO workflows VALUES(?,?,?,?,?,?)",
            (
                p.tenant_id,
                w["id"],
                w["name"],
                version,
                w["agent_id"],
                canonical(w["nodes"]),
            ),
        )
        audit(
            db,
            p.tenant_id,
            "workflow.created",
            workflow_id=w["id"],
            version=version,
            actor=p.user_id,
        )
        return w


def submit(
    s: Store | PostgresStore,
    p: Principal,
    wid: str,
    data: RunRequest,
    key: str,
    plan: agents.LoopRequest | None = None,
) -> dict:
    owner(p)
    t = p.tenant_id
    signature = hash_({"workflow_id": wid, **data.model_dump()})
    if plan:
        signature = hash_([wid, p.user_id, plan.model_dump()])
    if not 1 <= len(key) <= 128:
        raise DomainError(400, "Idempotency-Key must contain 1–128 characters")
    with s.tx() as db:
        previous = db.execute(
            "SELECT * FROM runs WHERE tenant_id=? AND idempotency_key=?", (t, key)
        ).fetchone()
        if previous:
            if previous["request_hash"] != signature:
                raise DomainError(409, "Idempotency key used with different request")
            return public_run(previous)
        if (
            getattr(s, "hosted", False)
            and db.execute("SELECT count(*) FROM runs WHERE tenant_id=?", (t,)).fetchone()[0] >= 100
        ):
            raise DomainError(429, "Hosted demo run limit reached")
        if plan:
            wid = agents.workflow(db, t, wid, plan)
        w = row(db, "SELECT * FROM workflows WHERE tenant_id=? AND id=?", (t, wid))
        active = db.execute(
            "SELECT count(*) FROM runs WHERE tenant_id=? AND status NOT IN ('COMPLETED','FAILED','CANCELLED')",
            (t,),
        ).fetchone()[0]
        if active >= 1000:
            raise DomainError(429, "Tenant active-run limit reached")
        rid = id_()
        now = time.time()
        db.execute(
            "INSERT INTO runs(tenant_id,id,workflow_id,submitted_by,idempotency_key,request_hash,status,created_at,updated_at,budget,priority) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                t,
                rid,
                wid,
                p.user_id,
                key,
                signature,
                "QUEUED",
                now,
                now,
                data.budget,
                data.priority,
            ),
        )
        if plan:
            agents.start(db, t, rid, plan, now, p)
        elif not json.loads(w["nodes"]):
            raise DomainError(422, "Use the agent submission endpoint")
        for n in json.loads(w["nodes"]):
            if agents.references(n["args"]):
                db.execute(
                    "INSERT INTO deferred_steps VALUES(?,?,?,?)", (t, rid, n["key"], canonical(n))
                )
                continue
            digest = hash_(
                {
                    "tenant": t,
                    "run": rid,
                    "workflow": wid,
                    "agent": w["agent_id"],
                    "submitted_by": p.user_id,
                    "step": n,
                }
            )
            db.execute(
                "INSERT INTO steps(tenant_id,run_id,key,capability,args,depends_on,digest) VALUES(?,?,?,?,?,?,?)",
                (
                    t,
                    rid,
                    n["key"],
                    n["capability"],
                    canonical(n["args"]),
                    canonical(n["depends_on"]),
                    digest,
                ),
            )
        audit(
            db,
            t,
            "run.queued",
            rid,
            actor=p.user_id,
            workflow_id=wid,
            budget=data.budget,
        )
        return public_run(row(db, "SELECT * FROM runs WHERE tenant_id=? AND id=?", (t, rid)))


def public_run(r: sqlite3.Row | dict) -> dict:
    return {
        k: r[k]
        for k in [
            "id",
            "workflow_id",
            "status",
            "created_at",
            "updated_at",
            "budget",
            "spent",
            "reserved",
            "priority",
        ]
    }


def detail(db, t: str, rid: str) -> dict:
    r = public_run(row(db, "SELECT * FROM runs WHERE tenant_id=? AND id=?", (t, rid)))
    r["steps"] = [
        decoded(x, ("depends_on", "result"))
        for x in rows(
            db,
            "SELECT key,capability,status,depends_on,attempts,result,error FROM steps WHERE tenant_id=? AND run_id=? ORDER BY rowid",
            (t, rid),
        )
    ]
    return r


def policy(db, t: str, cap: str) -> tuple[str, int]:
    p = db.execute(
        "SELECT effect,version FROM policies WHERE tenant_id=? AND capability=?",
        (t, cap),
    ).fetchone()
    return (p["effect"], p["version"]) if p else ("deny", 0)


def set_policy(s: Store | PostgresStore, p: Principal, cap: str, effect: str) -> dict:
    owner(p)
    if cap not in ARG_TYPES:
        raise DomainError(404, "Unknown capability")
    with s.tx() as db:
        db.execute(
            "INSERT INTO policies(tenant_id,capability,effect) VALUES(?,?,?) ON CONFLICT(tenant_id,capability) DO UPDATE SET effect=excluded.effect,version=version+1",
            (p.tenant_id, cap, effect),
        )
        version = policy(db, p.tenant_id, cap)[1]
        audit(
            db,
            p.tenant_id,
            "policy.updated",
            actor=p.user_id,
            capability=cap,
            effect=effect,
            version=version,
        )
    return {"capability": cap, "effect": effect, "version": version}


def step_context(db, t: str, rid: str, key: str) -> sqlite3.Row:
    return row(
        db,
        """SELECT s.*,r.status AS run_status,r.submitted_by,r.workflow_id,w.agent_id,a.capabilities,a.providers
    FROM steps s JOIN runs r ON r.tenant_id=s.tenant_id AND r.id=s.run_id
    JOIN workflows w ON w.tenant_id=r.tenant_id AND w.id=r.workflow_id
    JOIN agents a ON a.tenant_id=w.tenant_id AND a.id=w.agent_id
    WHERE s.tenant_id=? AND s.run_id=? AND s.key=?""",
        (t, rid, key),
    )


def release(db, st: sqlite3.Row, settled: int = 0) -> None:
    amount = st["reserved"]
    if settled > amount:
        raise RuntimeError("Actual cost exceeds reservation")
    if amount:
        db.execute(
            "UPDATE runs SET reserved=reserved-?,spent=spent+? WHERE tenant_id=? AND id=?",
            (amount, settled, st["tenant_id"], st["run_id"]),
        )
        db.execute(
            "UPDATE tenants SET reserved=reserved-?,spent=spent+? WHERE id=?",
            (amount, settled, st["tenant_id"]),
        )
        db.execute(
            "UPDATE steps SET reserved=0 WHERE tenant_id=? AND run_id=? AND key=?",
            (st["tenant_id"], st["run_id"], st["key"]),
        )


def refresh(db, t: str, rid: str) -> None:
    run = row(db, "SELECT status FROM runs WHERE tenant_id=? AND id=?", (t, rid))
    if run["status"] in TERMINAL:
        return
    try:
        agents.ready(db, t, rid)
    except (ValueError, KeyError, TypeError):
        stop_run(db, t, rid, "FAILED", "Invalid predecessor result")
        return
    states = {
        r["status"]
        for r in db.execute("SELECT status FROM steps WHERE tenant_id=? AND run_id=?", (t, rid))
    }
    if states == {"COMPLETED"}:
        status = "COMPLETED"
    elif "RUNNING" in states:
        status = "RUNNING"
    elif "WAITING_APPROVAL" in states:
        status = "WAITING_APPROVAL"
    elif states == {"QUEUED"}:
        status = "QUEUED"
    else:
        status = "RUNNING"
    db.execute(
        "UPDATE runs SET status=?,updated_at=? WHERE tenant_id=? AND id=?",
        (status, time.time(), t, rid),
    )
    if status == "COMPLETED":
        audit(db, t, "run.completed", rid)


def stop_run(db, t: str, rid: str, status: str, reason: str, failed_key: str | None = None) -> None:
    if hasattr(db, "db"):
        db.execute("SELECT id FROM runs WHERE tenant_id=? AND id=? FOR UPDATE", (t, rid))
        pending = db.execute(
            """SELECT 1 FROM effect_intents WHERE tenant_id=? AND run_id=?
            AND outcome_state IN ('INDETERMINATE','PARTIAL_OR_CONFLICT') LIMIT 1""",
            (t, rid),
        ).fetchone()
        if pending and status == "CANCELLED":
            raise DomainError(409, "Reconcile outstanding effects before cancellation")
    r = row(db, "SELECT status FROM runs WHERE tenant_id=? AND id=?", (t, rid))
    if r["status"] in TERMINAL:
        return
    for st in db.execute(
        "SELECT * FROM steps WHERE tenant_id=? AND run_id=? AND status NOT IN ('COMPLETED','FAILED','CANCELLED')",
        (t, rid),
    ).fetchall():
        if (
            hasattr(db, "db")
            and db.execute(
                """SELECT 1 FROM effect_intents WHERE tenant_id=?
                AND run_id=? AND node_id=? AND outcome_state IN ('INDETERMINATE','PARTIAL_OR_CONFLICT')""",
                (t, rid, st["key"]),
            ).fetchone()
        ):
            continue
        release(db, st)
        new = "FAILED" if st["key"] == failed_key else "CANCELLED"
        db.execute(
            "UPDATE steps SET status=?,error=?,fence=fence+1,lease_until=NULL,worker_id=NULL WHERE tenant_id=? AND run_id=? AND key=?",
            (new, reason, t, rid, st["key"]),
        )
    db.execute(
        "UPDATE approvals SET status='CANCELLED' WHERE tenant_id=? AND run_id=? AND status IN ('PENDING','APPROVED')",
        (t, rid),
    )
    db.execute(
        "UPDATE runs SET status=?,updated_at=? WHERE tenant_id=? AND id=?",
        (status, time.time(), t, rid),
    )
    audit(db, t, "run." + status.lower(), rid, reason=reason, step=failed_key)


def cancel(s: Store | PostgresStore, p: Principal, rid: str) -> dict:
    owner(p)
    with s.tx() as db:
        existing = row(db, "SELECT status FROM runs WHERE tenant_id=? AND id=?", (p.tenant_id, rid))
        if existing["status"] not in TERMINAL:
            audit(db, p.tenant_id, "run.cancel_requested", rid, actor=p.user_id)
        stop_run(db, p.tenant_id, rid, "CANCELLED", "Cancelled by owner")
        return detail(db, p.tenant_id, rid)


def approval_current(db, st, version: int, now: float) -> sqlite3.Row | None:
    return db.execute(
        "SELECT * FROM approvals WHERE tenant_id=? AND run_id=? AND step_key=? AND digest=? AND policy_version=? AND status='APPROVED' AND expires_at>? ORDER BY expires_at DESC LIMIT 1",
        (st["tenant_id"], st["run_id"], st["key"], st["digest"], version, now),
    ).fetchone()


def decide(s: Store | PostgresStore, p: Principal, aid: str, approve: bool) -> dict:
    if p.role != "approver":
        raise DomainError(403, "Independent approver required")
    with s.tx() as db:
        a = row(db, "SELECT * FROM approvals WHERE tenant_id=? AND id=?", (p.tenant_id, aid))
        st = step_context(db, p.tenant_id, a["run_id"], a["step_key"])
        if st["submitted_by"] == p.user_id:
            raise DomainError(403, "Cannot approve own run")
        if (
            a["status"] != "PENDING"
            or a["expires_at"] <= time.time()
            or st["status"] != "WAITING_APPROVAL"
        ):
            raise DomainError(409, "Approval is not pending or has expired")
        effect, version = policy(db, p.tenant_id, st["capability"])
        effect_contract = None
        if getattr(s, "hosted", False):
            active = db.execute(
                """SELECT contract_json FROM effect_contracts WHERE tenant_id=? AND status='active'
                AND contract_json->>'tool_name'=? ORDER BY version DESC LIMIT 1""",
                (p.tenant_id, st["capability"]),
            ).fetchone()
            if active:
                from .effectplane.contracts import EffectContract

                effect_contract = EffectContract.model_validate(active["contract_json"])
        requires_effect_approval = bool(effect_contract and effect_contract.requires_pre_approval)
        if (
            (effect != "approval" and not requires_effect_approval)
            or version != a["policy_version"]
            or a["digest"] != st["digest"]
        ):
            raise DomainError(409, "Action or policy version changed")
        status = "APPROVED" if approve else "REJECTED"
        db.execute(
            "UPDATE approvals SET status=?,decided_by=? WHERE tenant_id=? AND id=?",
            (status, p.user_id, p.tenant_id, aid),
        )
        audit(
            db,
            p.tenant_id,
            "approval." + status.lower(),
            a["run_id"],
            approval_id=aid,
            step=a["step_key"],
            actor=p.user_id,
            digest=a["digest"],
        )
        if approve:
            if requires_effect_approval and effect_contract is not None:
                from .effectplane.contracts import (
                    canonical_payload_sha256,
                    workflow_target_resource_id,
                )

                canonical_args = json.loads(st["args"])
                target = workflow_target_resource_id(canonical_args, a["run_id"], a["step_key"])
                digest = canonical_payload_sha256(
                    p.tenant_id,
                    effect_contract.contract_id,
                    effect_contract.version,
                    effect_contract.tool_name,
                    target,
                    canonical_args,
                )
                db.execute(
                    "DELETE FROM effect_action_approvals WHERE tenant_id=? AND run_id=? AND node_id=? AND canonical_payload_sha256=? AND consumed_at IS NULL AND expires_at<=?",
                    (p.tenant_id, a["run_id"], a["step_key"], digest, time.time()),
                )
                db.execute(
                    """INSERT INTO effect_action_approvals(approval_id,tenant_id,run_id,node_id,canonical_payload_sha256,approved_by,expires_at)
                    VALUES(?,?,?,?,?,?,?)""",
                    (
                        id_(),
                        p.tenant_id,
                        a["run_id"],
                        a["step_key"],
                        digest,
                        p.user_id,
                        datetime.fromtimestamp(a["expires_at"], timezone.utc),
                    ),
                )
                audit(
                    db,
                    p.tenant_id,
                    "effect.approval.granted",
                    a["run_id"],
                    node_id=a["step_key"],
                    digest=digest,
                    actor=p.user_id,
                )
            db.execute(
                "UPDATE steps SET status='QUEUED' WHERE tenant_id=? AND run_id=? AND key=?",
                (p.tenant_id, a["run_id"], a["step_key"]),
            )
            refresh(db, p.tenant_id, a["run_id"])
        else:
            stop_run(
                db,
                p.tenant_id,
                a["run_id"],
                "FAILED",
                "Approval rejected",
                a["step_key"],
            )
        return {"id": aid, "status": status}


@dataclass(frozen=True)
class Claim:
    tenant_id: str
    run_id: str
    key: str
    capability: str
    args: dict
    providers: list[str]
    worker_id: str
    fence: int
    lease_until: float
    planning: bool = False


def reap(db, now: float, *, effectplane_enabled: bool = False) -> None:
    for expired in db.execute(
        "SELECT tenant_id,run_id,key FROM steps WHERE status='RUNNING' AND lease_until<=?",
        (now,),
    ).fetchall():
        t, r, k = tuple(expired)
        st = row(
            db,
            "SELECT * FROM steps WHERE tenant_id=? AND run_id=? AND key=?",
            (t, r, k),
        )
        if st["status"] != "RUNNING" or st["lease_until"] > now:
            continue
        if effectplane_enabled:
            effect = db.execute(
                """SELECT intent_id,outcome_state,dispatch_phase FROM effect_intents
                WHERE tenant_id=? AND run_id=? AND node_id=?
                  AND outcome_state IN ('INDETERMINATE','PARTIAL_OR_CONFLICT')
                  AND dispatch_phase IN ('DISPATCHED','RECONCILING','COMPENSATING','ESCALATED')
                ORDER BY created_at DESC LIMIT 1""",
                (t, r, k),
            ).fetchone()
            if effect:
                db.execute(
                    "UPDATE steps SET status='WAITING_EFFECT_RECONCILIATION',fence=fence+1,worker_id=NULL,lease_until=NULL,error=NULL WHERE tenant_id=? AND run_id=? AND key=?",
                    (t, r, k),
                )
                audit(
                    db,
                    t,
                    "task.effect_reconciliation_required",
                    r,
                    step=k,
                    intent_id=str(effect["intent_id"]),
                    outcome_state=effect["outcome_state"],
                    phase=effect["dispatch_phase"],
                )
                continue
        release(db, st)
        audit(
            db,
            t,
            "task.lease_expired",
            r,
            step=k,
            attempt=st["attempts"],
            fence=st["fence"],
        )
        if st["attempts"] >= MAX_ATTEMPTS:
            stop_run(db, t, r, "FAILED", "Retry limit exceeded", k)
        else:
            db.execute(
                "UPDATE steps SET status='QUEUED',worker_id=NULL,lease_until=NULL,fence=fence+1,error=NULL WHERE tenant_id=? AND run_id=? AND key=?",
                (t, r, k),
            )
            refresh(db, t, r)
    for a in db.execute(
        "SELECT * FROM approvals WHERE status='PENDING' AND expires_at<=?", (now,)
    ).fetchall():
        if not db.execute(
            "UPDATE approvals SET status='EXPIRED' WHERE tenant_id=? AND id=? AND status='PENDING'",
            (a["tenant_id"], a["id"]),
        ).rowcount:
            continue
        audit(db, a["tenant_id"], "approval.expired", a["run_id"], step=a["step_key"])
        stop_run(db, a["tenant_id"], a["run_id"], "FAILED", "Approval expired", a["step_key"])
    # If policy changes while waiting, invalidate old requests; re-evaluate on next claim.
    for a in db.execute(
        "SELECT a.*,s.capability FROM approvals a JOIN steps s ON s.tenant_id=a.tenant_id AND s.run_id=a.run_id AND s.key=a.step_key WHERE a.status='PENDING'"
    ).fetchall():
        _, version = policy(db, a["tenant_id"], a["capability"])
        if version != a["policy_version"]:
            if not db.execute(
                "UPDATE approvals SET status='CANCELLED' WHERE tenant_id=? AND id=? AND status='PENDING'",
                (a["tenant_id"], a["id"]),
            ).rowcount:
                continue
            audit(
                db,
                a["tenant_id"],
                "approval.invalidated",
                a["run_id"],
                step=a["step_key"],
                reason="policy version changed",
            )
            db.execute(
                "UPDATE steps SET status='QUEUED' WHERE tenant_id=? AND run_id=? AND key=? AND status='WAITING_APPROVAL'",
                (a["tenant_id"], a["run_id"], a["step_key"]),
            )
            refresh(db, a["tenant_id"], a["run_id"])


def claim(s: Store | PostgresStore, worker_id: str, lease_seconds: float = 10) -> Claim | None:
    with s.tx() as db:
        now = time.time()
        db.execute(
            "INSERT INTO workers VALUES(?,?) ON CONFLICT(id) DO UPDATE SET last_seen=excluded.last_seen",
            (worker_id, now),
        )
        reap(db, now, effectplane_enabled=getattr(s, "hosted", False))
        for expired in db.execute(
            """SELECT l.tenant_id,l.run_id FROM agent_loops l JOIN runs r
          ON r.tenant_id=l.tenant_id AND r.id=l.run_id WHERE l.deadline<=?
          AND r.status NOT IN ('FAILED','CANCELLED','COMPLETED')""",
            (now,),
        ).fetchall():
            stop_run(db, expired[0], expired[1], "FAILED", "Agent deadline exceeded")
        candidates = db.execute("""SELECT s.tenant_id,s.run_id,s.key FROM steps s JOIN runs r ON r.tenant_id=s.tenant_id AND r.id=s.run_id
          WHERE s.status='QUEUED' AND r.status NOT IN ('COMPLETED','FAILED','CANCELLED')
          ORDER BY r.priority DESC,r.created_at,s.rowid""").fetchall()
        for candidate in candidates:
            t, r, k = tuple(candidate)
            st = step_context(db, t, r, k)
            if st["status"] != "QUEUED" or st["run_status"] in TERMINAL:
                continue
            deps = json.loads(st["depends_on"])
            complete = {
                v[0]
                for v in db.execute(
                    "SELECT key FROM steps WHERE tenant_id=? AND run_id=? AND status='COMPLETED'",
                    (t, r),
                )
            }
            if not set(deps) <= complete:
                continue
            cap = st["capability"]
            effect, version = policy(db, t, cap)
            if (
                cap not in json.loads(st["capabilities"])
                or effect == "deny"
                or cap not in ARG_TYPES
            ):
                audit(db, t, "policy.denied", r, step=k, capability=cap)
                stop_run(db, t, r, "FAILED", "Capability denied", k)
                continue
            approved = approval_current(db, st, version, now)
            active_contract = None
            if getattr(s, "hosted", False) and cap != "mcp.inspect":
                active_contract = db.execute(
                    """SELECT contract_json FROM effect_contracts WHERE tenant_id=? AND status='active'
                    AND contract_json->>'tool_name'=? ORDER BY version DESC LIMIT 1""",
                    (t, cap),
                ).fetchone()
            try:
                loop = agents.current(db, t, r)
                if loop and active_contract:
                    raise ValueError("External tool")
            except (ValueError, KeyError):
                stop_run(db, t, r, "FAILED", "Expired or incompatible tool", k)
                continue
            effect_contract = None
            if active_contract:
                from .effectplane.contracts import EffectContract

                effect_contract = EffectContract.model_validate(active_contract["contract_json"])
            effect_contract_requires_approval = bool(
                effect_contract and effect_contract.requires_pre_approval
            )
            if effect_contract and effect_contract.effect_class.value == "IRREVERSIBLE":
                upstream_intents = (
                    db.execute(
                        """SELECT node_id,outcome_state FROM effect_intents
                    WHERE tenant_id=? AND run_id=? AND node_id=ANY(?)""",
                        (t, r, deps),
                    ).fetchall()
                    if deps
                    else []
                )
                if any(intent["outcome_state"] != "CONFIRMED" for intent in upstream_intents):
                    continue
                uncertain_sibling = db.execute(
                    """SELECT 1 FROM effect_intents WHERE tenant_id=? AND run_id=?
                    AND outcome_state IN ('INDETERMINATE','PARTIAL_OR_CONFLICT')
                    AND dispatch_phase IN ('DISPATCHED','RECONCILING','COMPENSATING','ESCALATED') LIMIT 1""",
                    (t, r),
                ).fetchone()
                if uncertain_sibling:
                    continue
            if (effect == "approval" or effect_contract_requires_approval) and not approved:
                # One approval per logical action/version; new request if prior approval expired or policy changed.
                db.execute(
                    "UPDATE approvals SET status='EXPIRED' WHERE tenant_id=? AND run_id=? AND step_key=? AND status='APPROVED' AND expires_at<=?",
                    (t, r, k, now),
                )
                aid = id_()
                db.execute(
                    "INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,NULL)",
                    (
                        t,
                        aid,
                        r,
                        k,
                        st["digest"],
                        version,
                        "PENDING",
                        now + APPROVAL_TTL,
                    ),
                )
                db.execute(
                    "UPDATE steps SET status='WAITING_APPROVAL' WHERE tenant_id=? AND run_id=? AND key=?",
                    (t, r, k),
                )
                audit(
                    db,
                    t,
                    "approval.requested",
                    r,
                    step=k,
                    approval_id=aid,
                    digest=st["digest"],
                    policy_version=version,
                )
                refresh(db, t, r)
                continue
            amount = COST[cap]
            tenant = row(db, "SELECT budget,spent,reserved FROM tenants WHERE id=?", (t,))
            run = row(
                db,
                "SELECT budget,spent,reserved FROM runs WHERE tenant_id=? AND id=?",
                (t, r),
            )
            if (
                amount > tenant["budget"] - tenant["spent"] - tenant["reserved"]
                or amount > run["budget"] - run["spent"] - run["reserved"]
            ):
                audit(db, t, "budget.exceeded", r, step=k, required=amount)
                stop_run(db, t, r, "FAILED", "Budget exhausted", k)
                continue
            db.execute("UPDATE tenants SET reserved=reserved+? WHERE id=?", (amount, t))
            db.execute(
                "UPDATE runs SET reserved=reserved+? WHERE tenant_id=? AND id=?",
                (amount, t, r),
            )
            fence = st["fence"] + 1
            expiry = now + lease_seconds
            db.execute(
                "UPDATE steps SET status='RUNNING',attempts=attempts+1,fence=?,worker_id=?,lease_until=?,reserved=? WHERE tenant_id=? AND run_id=? AND key=?",
                (fence, worker_id, expiry, amount, t, r, k),
            )
            audit(
                db,
                t,
                "policy.allowed",
                r,
                step=k,
                capability=cap,
                policy_version=version,
                approval_id=approved["id"] if approved else None,
            )
            audit(
                db,
                t,
                "task.claimed",
                r,
                step=k,
                worker_id=worker_id,
                fence=fence,
                attempt=st["attempts"] + 1,
                reserved=amount,
            )
            refresh(db, t, r)
            return Claim(
                t,
                r,
                k,
                cap,
                json.loads(st["args"]),
                json.loads(st["providers"]),
                worker_id,
                fence,
                expiry,
                bool(loop),
            )
        return None


def authorize_local_call(store, task: Claim) -> bool:
    """Recheck current permissions and the lease before a planner or MCP call."""
    if not task.planning and task.capability != "mcp.inspect":
        return True
    with store.tx() as db:
        t, r, key = task.tenant_id, task.run_id, task.key
        step = step_context(db, t, r, key)
        now = time.time()
        if (
            step["status"] != "RUNNING"
            or step["worker_id"] != task.worker_id
            or step["fence"] != task.fence
            or step["lease_until"] <= now
            or step["run_status"] in TERMINAL
        ):
            return False
        effect, version = policy(db, t, step["capability"])
        try:
            agents.current(db, t, r)
        except (ValueError, KeyError):
            stop_run(db, t, r, "FAILED", "Expired or incompatible tool", key)
            return False
        if (
            step["capability"] not in json.loads(step["capabilities"])
            or effect == "deny"
            or (effect == "approval" and not approval_current(db, step, version, now))
        ):
            stop_run(db, t, r, "FAILED", "Authorization changed before call", key)
            return False
        return True


def execute(c: Claim) -> dict:
    """Run bounded model requests and local computations; external tools stay in EffectPlane."""
    args = ARG_TYPES[c.capability].model_validate(c.args).model_dump()
    if c.capability == "model.generate":
        from .models import generate

        result, attempted = generate(
            args["prompt"], c.providers, simulate_failure=args["simulate_failure"]
        )
        return {
            "provider": result.provider,
            "attempted": attempted,
            "mock": result.provider.startswith("mock-"),
            "summary": agents.mock_plan(args["prompt"])
            if c.planning and result.provider.startswith("mock-")
            else result.text,
            "model": result.model,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cost_microusd": result.cost_microusd,
            "input_digest": hash_(args["prompt"]),
        }
    if c.capability == "mcp.inspect":
        from .local_mcp import inspect_text

        return inspect_text(args)
    if c.capability == "document.inspect":
        return {
            "word_count": len(args["text"].split()),
            "character_count": len(args["text"]),
            "digest": hash_(args["text"]),
            "mock": True,
        }
    if c.capability == "finance.record":
        return {
            "reference": args["reference"],
            "amount": args["amount"],
            "simulated": True,
        }
    raise RuntimeError("Unknown capability")


def finish(
    s: Store | PostgresStore, c: Claim, result: dict | None, error: str | None = None
) -> bool:
    with s.tx() as db:
        now = time.time()
        st = step_context(db, c.tenant_id, c.run_id, c.key)
        t, r, k = c.tenant_id, c.run_id, c.key
        if (
            st["status"] != "RUNNING"
            or st["fence"] != c.fence
            or st["worker_id"] != c.worker_id
            or st["lease_until"] <= now
            or st["run_status"] in TERMINAL
        ):
            return False
        # Reauthorize under the current policy at the actual database-effect boundary.
        effect, version = policy(db, t, st["capability"])
        approved = approval_current(db, st, version, now)
        if (
            effect == "deny"
            or st["capability"] not in json.loads(st["capabilities"])
            or (effect == "approval" and not approved)
        ):
            audit(
                db,
                t,
                "policy.denied",
                r,
                step=k,
                reason="authorization changed before commit",
            )
            stop_run(db, t, r, "FAILED", "Authorization expired or changed", k)
            return False
        try:
            loop = agents.current(db, t, r)
        except (ValueError, KeyError):
            stop_run(db, t, r, "FAILED", "Expired or incompatible tool", k)
            return False
        if error:
            release(db, st)
            audit(
                db,
                t,
                "task.attempt_failed",
                r,
                step=k,
                attempt=st["attempts"],
                reason=error,
            )
            if st["attempts"] >= MAX_ATTEMPTS:
                stop_run(db, t, r, "FAILED", "Execution failed after retries", k)
            else:
                db.execute(
                    "UPDATE steps SET status='QUEUED',worker_id=NULL,lease_until=NULL,error=? WHERE tenant_id=? AND run_id=? AND key=?",
                    (error, t, r, k),
                )
                refresh(db, t, r)
            return True
        if result is None:
            raise RuntimeError("No result")
        if st["capability"] == "finance.record":
            args = json.loads(st["args"])
            db.execute(
                "INSERT INTO ledger VALUES(?,?,?,?,?)",
                (t, r, k, args["reference"], args["amount"]),
            )
        if approved:
            db.execute(
                "UPDATE approvals SET status='USED' WHERE tenant_id=? AND id=?",
                (t, approved["id"]),
            )
        release(db, st, COST[st["capability"]])
        db.execute(
            "UPDATE steps SET status='COMPLETED',result=?,error=NULL,lease_until=NULL,worker_id=NULL WHERE tenant_id=? AND run_id=? AND key=?",
            (canonical(result), t, r, k),
        )
        if len(result.get("attempted", [])) > 1:
            audit(
                db,
                t,
                "model.fallback",
                r,
                step=k,
                attempted=result["attempted"],
                provider=result["provider"],
            )
        usage = {
            name: result[name]
            for name in (
                "provider",
                "model",
                "input_tokens",
                "output_tokens",
                "cost_microusd",
            )
            if name in result
        }
        audit(
            db,
            t,
            "task.completed",
            r,
            step=k,
            fence=c.fence,
            cost=COST[st["capability"]],
            result_hash=hash_(result),
            **usage,
        )
        if loop:
            try:
                agents.advance(db, t, r, st, result, loop)
            except (ValueError, KeyError, TypeError, RecursionError):
                audit(db, t, "agent.stopped", r, step=k)
                stop_run(db, t, r, "FAILED", "Invalid proposal or execution limit")
                return True
        refresh(db, t, r)
        return True


def renew_lease(store, task: Claim, seconds: float) -> bool:
    with store.tx() as db:
        now = time.time()
        updated = db.execute(
            """UPDATE steps SET lease_until=?
            WHERE tenant_id=? AND run_id=? AND key=? AND worker_id=? AND fence=?
            AND status='RUNNING' AND lease_until>?""",
            (
                now + seconds,
                task.tenant_id,
                task.run_id,
                task.key,
                task.worker_id,
                task.fence,
                now,
            ),
        )
        return updated.rowcount == 1
