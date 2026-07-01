from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import (
    ApprovalCreate,
    ApprovalList,
    ApprovalResponse,
    ApproveInput,
    ReasonInput,
)
from app.security import Principal, authenticate, authorize
from app.service import (
    create_request,
    decide,
    get_request,
    list_requests,
    mutate_idempotently,
    request_dict,
)

router = APIRouter()
Db = Annotated[Session, Depends(get_db)]
Auth = Annotated[Principal, Depends(authenticate)]


def require_idempotency(key: str | None) -> str:
    if not key or not key.strip():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Idempotency-Key is required")
    if len(key) > 255:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Idempotency-Key is too long")
    return key


@router.get("/health")
def health() -> dict:
    return {"status": "ok"}


@router.get("/ready")
def ready(db: Db) -> dict:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, detail="Database unavailable"
        ) from exc
    return {"status": "ready"}


@router.post(
    "/api/v1/workspaces/{workspace_id}/approval-requests",
    response_model=ApprovalResponse,
    status_code=status.HTTP_201_CREATED,
)
def create(
    workspace_id: str,
    data: ApprovalCreate,
    request: Request,
    db: Db,
    principal: Auth,
    idempotency_key: Annotated[str | None, Header()] = None,
):
    authorize(principal, workspace_id, "approval:create")
    key = require_idempotency(idempotency_key)
    response, code, _ = mutate_idempotently(
        db,
        principal,
        request.method,
        request.url.path,
        key,
        data.model_dump(mode="json", by_alias=True),
        status.HTTP_201_CREATED,
        lambda: create_request(db, workspace_id, principal, data),
    )
    return JSONResponse(response, status_code=code)


@router.get("/api/v1/workspaces/{workspace_id}/approval-requests", response_model=ApprovalList)
def listing(
    workspace_id: str,
    db: Db,
    principal: Auth,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    authorize(principal, workspace_id, "approval:read")
    items, _total = list_requests(db, workspace_id, limit, offset)
    return {"items": [request_dict(item) for item in items], "limit": limit, "offset": offset}


@router.get(
    "/api/v1/workspaces/{workspace_id}/approval-requests/{request_id}",
    response_model=ApprovalResponse,
)
def retrieve(workspace_id: str, request_id: str, db: Db, principal: Auth):
    authorize(principal, workspace_id, "approval:read")
    return request_dict(get_request(db, workspace_id, request_id))


def transition(
    workspace_id: str,
    request_id: str,
    action: str,
    body: ApproveInput | ReasonInput,
    request: Request,
    db: Session,
    principal: Principal,
    idempotency_key: str | None,
):
    authorize(
        principal, workspace_id, "approval:cancel" if action == "cancel" else "approval:decide"
    )
    key = require_idempotency(idempotency_key)
    values = body.model_dump(mode="json")
    response, code, _ = mutate_idempotently(
        db,
        principal,
        request.method,
        request.url.path,
        key,
        values,
        status.HTTP_200_OK,
        lambda: decide(db, workspace_id, request_id, principal, action, **values),
    )
    return JSONResponse(response, status_code=code)


@router.post(
    "/api/v1/workspaces/{workspace_id}/approval-requests/{request_id}/approve",
    response_model=ApprovalResponse,
)
def approve(
    workspace_id: str,
    request_id: str,
    body: ApproveInput,
    request: Request,
    db: Db,
    principal: Auth,
    idempotency_key: Annotated[str | None, Header()] = None,
):
    return transition(
        workspace_id, request_id, "approve", body, request, db, principal, idempotency_key
    )


@router.post(
    "/api/v1/workspaces/{workspace_id}/approval-requests/{request_id}/reject",
    response_model=ApprovalResponse,
)
def reject(
    workspace_id: str,
    request_id: str,
    body: ReasonInput,
    request: Request,
    db: Db,
    principal: Auth,
    idempotency_key: Annotated[str | None, Header()] = None,
):
    return transition(
        workspace_id, request_id, "reject", body, request, db, principal, idempotency_key
    )


@router.post(
    "/api/v1/workspaces/{workspace_id}/approval-requests/{request_id}/cancel",
    response_model=ApprovalResponse,
)
def cancel(
    workspace_id: str,
    request_id: str,
    body: ReasonInput,
    request: Request,
    db: Db,
    principal: Auth,
    idempotency_key: Annotated[str | None, Header()] = None,
):
    return transition(
        workspace_id, request_id, "cancel", body, request, db, principal, idempotency_key
    )
