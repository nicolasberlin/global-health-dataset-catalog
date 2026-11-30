"""Requeue the existing work item without releasing its admitted capacity."""

from __future__ import annotations

from dataclasses import replace

from app.db.connection import _fetchone, _require_database_pool
from app.db.serialization import _jsonb
from app.policies.retries import plan_retry
from collector.diagnostics import Diagnostic


async def schedule_llm_retry(item_id, version, diagnostics, *, collection=False):
    """Requeue the same task while keeping its reserved processing slot.

    Return ``(handled, diagnostics)``. ``handled`` is true if the retry was
    scheduled or the original worker claim is no longer active. When false,
    the caller records the final failure with the returned diagnostics.
    """
    table = "collection_jobs" if collection else "repository_candidates"
    column = "status" if collection else "classification_status"
    running, queued = ("running", "pending") if collection else ("classifying", "queued")
    async with _require_database_pool().connection() as connection:
        async with connection.transaction():
            row = await _fetchone(
                connection,
                f"SELECT *, NOW() AS retry_now FROM {table} WHERE id = %s FOR UPDATE",
                (item_id,),
            )
            if row is None or row[column] != running or row["updated_at"] != version:
                return True, diagnostics  # Already committed or superseded.
            due, diagnostics = plan_retry(
                diagnostics,
                round_number=row["retry_round"],
                started_at=row["retry_started_at"] or row["updated_at"],
                now=row["retry_now"],
            )
            deadline = row.get("collection_deadline_at") if collection else None
            if deadline is not None and row["retry_now"] >= deadline:
                diagnostics = [
                    replace(item, recovery="manual") if item.recovery == "automatic" else item
                    for item in diagnostics
                ]
                if not any(item.code == "collection_budget_exhausted" for item in diagnostics):
                    diagnostics.append(Diagnostic("collection_budget_exhausted", "collection"))
                return False, diagnostics
            if due is None:
                return False, diagnostics
            # Only a new retry round earns a budget when it is next claimed.
            extra = (
                ", outcome = NULL, finished_at = NULL, collection_deadline_at = NULL"
                if collection
                else ""
            )
            await connection.execute(
                f"""
                UPDATE {table} SET {column} = %s, next_retry_at = %s,
                    retry_round = retry_round + 1, errors = %s, error = '', updated_at = NOW()
                    {extra} WHERE id = %s
            """,
                (queued, due, _jsonb([item.to_dict() for item in diagnostics]), item_id),
            )
            return True, diagnostics
