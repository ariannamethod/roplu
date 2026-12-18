"""Atomically admit one attempt from an explicit ordered list of local slots."""

from collections.abc import Sequence
from typing import Any

from roplu.execution import reservations, runner
from roplu.execution.backend import Backend
from roplu.execution.workload import revision
from roplu.state.config import IMAGE, Config
from roplu.state.db import Database, is_drained, utcnow
from roplu.workers.registry import _validate_id


class NoEligibleResource(ValueError):
    """No supplied slot can admit this request; no attempt was reserved."""


def _candidates(resources: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(resources, (list, tuple)) or not 1 <= len(resources) <= 64:
        raise ValueError("supply an ordered list of 1 to 64 local slots")
    candidates = tuple(resources)
    for resource in candidates:
        _validate_id(resource)
    if len(set(candidates)) != len(candidates):
        raise ValueError("candidate slots must be unique")
    return candidates


def reserve_any(
    db: Database,
    task_id: str,
    resources: Sequence[str],
    input_revision: str,
    image: str,
    limits: dict[str, int | float],
    daemon_id: str,
    *,
    ttl_s: int = 120,
    operation_id: str | None = None,
) -> str:
    """Choose and reserve the first eligible supplied slot under one writer lock.

    Every candidate must exist, including candidates after a usable slot.
    Only pre-admission eligibility can skip a candidate. Reservation or event
    failures escape and roll back the whole transaction.
    """
    candidates = _candidates(resources)
    config, key = reservations._request(
        db,
        task_id,
        input_revision,
        image,
        limits,
        daemon_id,
        ttl_s=ttl_s,
        operation_id=operation_id,
    )
    with db.write() as conn:
        now = utcnow()
        if is_drained(conn):
            raise ValueError("global drain is active")
        for resource in candidates:
            if (
                conn.execute(
                    "SELECT 1 FROM resources WHERE id=?", (resource,)
                ).fetchone()
                is None
            ):
                raise KeyError(resource)
        for resource in candidates:
            if conn.execute(
                "SELECT 1 FROM attempts WHERE resource_id=? AND phase <> 'RELEASED'",
                (resource,),
            ).fetchone():
                continue
            try:
                reservations._check_worker(conn, resource, now, config.heartbeat_ttl_s)
            except ValueError:
                continue
            reservations._reserve(
                conn,
                task_id,
                resource,
                input_revision,
                image,
                config,
                daemon_id,
                key,
                now,
            )
            break
        else:
            raise NoEligibleResource("no eligible candidate slot")
    return key


def submit_any(
    db: Database,
    backend: Backend,
    cfg: Config,
    task_id: str,
    resources: Sequence[str],
    payload: bytes,
    *,
    operation_id: str | None = None,
) -> dict[str, Any]:
    """Admit one candidate, then use the existing lifecycle without fallback."""
    candidates = _candidates(resources)
    preflight = getattr(backend, "preflight", None)
    if preflight is not None:
        preflight()
    daemon_id = backend.daemon_id
    key = reserve_any(
        db,
        task_id,
        candidates,
        revision(payload),
        IMAGE,
        cfg.limits(),
        daemon_id,
        ttl_s=cfg.heartbeat_ttl_s,
        operation_id=operation_id,
    )
    return runner._run_reserved(db, backend, cfg, key, daemon_id, payload)
