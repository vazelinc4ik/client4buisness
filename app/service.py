import hashlib
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models import (
    ApprovalRequest,
    ApprovalReviewer,
    AuditLog,
    IdempotencyKey,
    OutboxEvent,
)
from app.schemas import ApprovalCreate, ApprovalResponse
from app.security import Principal, sanitize

EMAIL_OR_URL = re.compile(r"\b[\w.+-]+@[\w.-]+\.\w+\b|https?://\S+", re.IGNORECASE)
SECRET_ASSIGNMENT = re.compile(r"(?i)\b(token|secret|password|storage.?key)\s*[:=]\s*\S+")


def safe_text(value: str | None) -> str | None:
    if value is None:
        return None
    value = EMAIL_OR_URL.sub("[REDACTED]", value)
    return SECRET_ASSIGNMENT.sub("[REDACTED]", value)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def request_dict(item: ApprovalRequest) -> dict[str, Any]:
    data = {
        "id": item.id,
        "workspaceId": item.workspace_id,
        "sourceType": item.source_type,
        "sourceId": item.source_id,
        "title": item.title,
        "description": item.description,
        "reviewerUserIds": [reviewer.reviewer_user_id for reviewer in item.reviewers],
        "status": item.status,
        "createdByUserId": item.created_by_user_id,
        "decidedByUserId": item.decided_by_user_id,
        "decisionComment": item.decision_comment,
        "decisionReason": item.decision_reason,
        "createdAt": as_utc(item.created_at),
        "updatedAt": as_utc(item.updated_at),
        "decidedAt": as_utc(item.decided_at),
    }
    return ApprovalResponse.model_validate(data).model_dump(mode="json", by_alias=True)


def body_hash(body: dict) -> str:
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def find_idempotency(
    db: Session, principal: Principal, method: str, path: str, key: str
) -> IdempotencyKey | None:
    return db.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.workspace_id == principal.workspace_id,
            IdempotencyKey.user_id == principal.user_id,
            IdempotencyKey.method == method,
            IdempotencyKey.path == path,
            IdempotencyKey.idempotency_key == key,
        )
    )


def mutate_idempotently(
    db: Session,
    principal: Principal,
    method: str,
    path: str,
    key: str,
    body: dict,
    success_code: int,
    operation: Callable[[], ApprovalRequest],
) -> tuple[dict, int, bool]:
    digest = body_hash(body)
    previous = find_idempotency(db, principal, method, path, key)
    if previous:
        if previous.request_hash != digest:
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="Idempotency key reused with different request"
            )
        return previous.response_body, previous.response_status_code, True

    try:
        item = operation()
        db.flush()
        response = request_dict(item)
        db.add(
            IdempotencyKey(
                workspace_id=principal.workspace_id,
                user_id=principal.user_id,
                method=method,
                path=path,
                idempotency_key=key,
                request_hash=digest,
                response_status_code=success_code,
                response_body=response,
            )
        )
        db.commit()
        return response, success_code, False
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        # A concurrent request can win the unique idempotency constraint.
        previous = find_idempotency(db, principal, method, path, key)
        if previous and previous.request_hash == digest:
            return previous.response_body, previous.response_status_code, True
        if previous:
            raise HTTPException(
                status.HTTP_409_CONFLICT, detail="Idempotency key reused with different request"
            ) from exc
        raise


def _side_effects(
    db: Session,
    item: ApprovalRequest,
    actor: str,
    action: str,
    from_status: str | None,
    comment: str | None = None,
    reason: str | None = None,
) -> None:
    clean_comment, clean_reason = safe_text(comment), safe_text(reason)
    db.add(
        AuditLog(
            workspace_id=item.workspace_id,
            approval_request_id=item.id,
            actor_user_id=actor,
            action=action,
            from_status=from_status,
            to_status=item.status,
            comment=clean_comment,
            reason=clean_reason,
        )
    )
    db.add(
        OutboxEvent(
            workspace_id=item.workspace_id,
            aggregate_type="approval_request",
            aggregate_id=item.id,
            event_type=f"approval_request.{item.status if action != 'create' else 'created'}",
            payload=sanitize(
                {
                    "approvalRequestId": item.id,
                    "workspaceId": item.workspace_id,
                    "status": item.status,
                    "actorUserId": actor,
                }
            ),
        )
    )


def create_request(
    db: Session, workspace_id: str, principal: Principal, data: ApprovalCreate
) -> ApprovalRequest:
    item = ApprovalRequest(
        workspace_id=workspace_id,
        source_type=data.source_type.value,
        source_id=data.source_id,
        title=data.title,
        description=data.description,
        created_by_user_id=principal.user_id,
    )
    item.reviewers = [
        ApprovalReviewer(workspace_id=workspace_id, reviewer_user_id=user_id)
        for user_id in data.reviewer_user_ids
    ]
    db.add(item)
    db.flush()
    _side_effects(db, item, principal.user_id, "create", None)
    return item


def get_request(db: Session, workspace_id: str, request_id: str, lock: bool = False):
    query = (
        select(ApprovalRequest)
        .options(selectinload(ApprovalRequest.reviewers))
        .where(
            ApprovalRequest.id == request_id,
            ApprovalRequest.workspace_id == workspace_id,
        )
    )
    if lock:
        query = query.with_for_update()
    item = db.scalar(query)
    if not item:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Approval request not found")
    return item


def list_requests(db: Session, workspace_id: str, limit: int, offset: int) -> tuple[list, int]:
    items = db.scalars(
        select(ApprovalRequest)
        .options(selectinload(ApprovalRequest.reviewers))
        .where(ApprovalRequest.workspace_id == workspace_id)
        .order_by(ApprovalRequest.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    total = db.scalar(
        select(func.count())
        .select_from(ApprovalRequest)
        .where(ApprovalRequest.workspace_id == workspace_id)
    )
    return list(items), int(total or 0)


def decide(
    db: Session,
    workspace_id: str,
    request_id: str,
    principal: Principal,
    action: str,
    comment: str | None = None,
    reason: str | None = None,
) -> ApprovalRequest:
    item = get_request(db, workspace_id, request_id, lock=True)
    if item.status != "pending":
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail=f"Approval request is already {item.status}"
        )
    target = {"approve": "approved", "reject": "rejected", "cancel": "cancelled"}[action]
    item.status = target
    item.decided_by_user_id = principal.user_id
    item.decision_comment = safe_text(comment)
    item.decision_reason = safe_text(reason)
    item.decided_at = datetime.now(UTC)
    item.updated_at = item.decided_at
    _side_effects(db, item, principal.user_id, action, "pending", comment, reason)
    db.flush()
    return item
