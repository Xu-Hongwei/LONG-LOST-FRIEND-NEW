"""Task dependencies and report freshness, evaluated from one transaction snapshot.

The repository supplies current heads and basis. These rules do not read a
database or change state; callers must check and write inside the same transaction.
"""
from collections.abc import Mapping
from typing import Any

Record = Mapping[str, Any]
ACTIVE = ('queued', 'running')


def task_input_current(kind: str, data: Record, acceptance_id: str | None,
                       chapter: Record, basis: list, prior_ready: bool) -> bool:
    if data['basis'] != basis or not prior_ready:
        return False
    if kind == 'extract_facts':
        return chapter['acceptance_id'] == acceptance_id and chapter['dependency_status'] == 'current'
    return (data['plan_id'] == chapter['selected_plan_id']
            and data['working_version_id'] == chapter['working_version_id']
            and data['candidate_plan_id'] == chapter['candidate_plan_id'])


def review_stale(review: Record, chapter: Record, basis: list, prior_ready: bool) -> bool:
    return (review['version_id'] != chapter['working_version_id']
            or review['plan_id'] != chapter['selected_plan_id']
            or review['basis'] != basis or not prior_ready)


def fact_stale(fact: Record, latest_id: str, chapter: Record, basis: list) -> bool:
    return (fact['id'] != latest_id or fact['acceptance_id'] != chapter['acceptance_id']
            or fact['basis'] != basis or chapter['dependency_status'] != 'current')


def facts_retryable(status: str) -> bool:
    # A successful extraction is immutable. Only explicit author corrections can
    # replace its meaning; duplicate retries must not create another model call.
    return status not in (*ACTIVE, 'succeeded')
