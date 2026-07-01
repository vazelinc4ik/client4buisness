import pytest
from sqlalchemy import func, select

from app.models import ApprovalRequest, AuditLog, IdempotencyKey, OutboxEvent


def test_health_and_ready(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/ready").json() == {"status": "ready"}


def test_auth_headers_required(client):
    response = client.get("/api/v1/workspaces/ws_1/approval-requests")
    assert response.status_code == 401


def test_create_get_and_list(client, headers, create_request):
    created = create_request()
    assert created.status_code == 201
    body = created.json()
    assert body["status"] == "pending"
    assert body["workspaceId"] == "ws_1"
    assert body["reviewerUserIds"] == ["usr_1", "usr_2"]

    listed = client.get(
        "/api/v1/workspaces/ws_1/approval-requests?limit=10&offset=0", headers=headers
    )
    assert listed.status_code == 200
    assert listed.json()["items"][0]["id"] == body["id"]

    fetched = client.get(f"/api/v1/workspaces/ws_1/approval-requests/{body['id']}", headers=headers)
    assert fetched.status_code == 200
    assert fetched.json() == body


def test_workspace_isolation(client, headers, create_request):
    request_id = create_request().json()["id"]
    other = {
        **headers,
        "X-Workspace-Id": "ws_2",
    }
    assert (
        client.get(
            f"/api/v1/workspaces/ws_2/approval-requests/{request_id}", headers=other
        ).status_code
        == 404
    )
    assert (
        client.get("/api/v1/workspaces/ws_2/approval-requests", headers=other).json()["items"] == []
    )


def test_path_header_workspace_mismatch(client, headers):
    assert (
        client.get("/api/v1/workspaces/ws_2/approval-requests", headers=headers).status_code == 403
    )


@pytest.mark.parametrize(
    ("method", "permissions"),
    [
        ("post", "approval:read"),
        ("get", "approval:create"),
    ],
)
def test_permissions(client, headers, payload, method, permissions):
    limited = {**headers, "X-Permissions": permissions, "Idempotency-Key": "permission"}
    call = getattr(client, method)
    response = call(
        "/api/v1/workspaces/ws_1/approval-requests",
        headers=limited,
        **({"json": payload} if method == "post" else {}),
    )
    assert response.status_code == 403


@pytest.mark.parametrize(
    ("action", "body", "expected"),
    [
        ("approve", {"comment": "Approved"}, "approved"),
        ("reject", {"reason": "Brand tone is wrong"}, "rejected"),
        ("cancel", {"reason": "Draft was removed"}, "cancelled"),
    ],
)
def test_transitions(client, headers, create_request, action, body, expected):
    request_id = create_request().json()["id"]
    response = client.post(
        f"/api/v1/workspaces/ws_1/approval-requests/{request_id}/{action}",
        json=body,
        headers={**headers, "Idempotency-Key": action},
    )
    assert response.status_code == 200
    assert response.json()["status"] == expected
    assert response.json()["decidedByUserId"] == "usr_actor"


@pytest.mark.parametrize("first", ["approve", "reject", "cancel"])
@pytest.mark.parametrize("second", ["approve", "reject", "cancel"])
def test_final_states_cannot_transition(client, headers, create_request, first, second):
    request_id = create_request().json()["id"]
    bodies = {
        "approve": {"comment": "ok"},
        "reject": {"reason": "no"},
        "cancel": {"reason": "gone"},
    }
    url = f"/api/v1/workspaces/ws_1/approval-requests/{request_id}"
    assert (
        client.post(
            f"{url}/{first}",
            json=bodies[first],
            headers={**headers, "Idempotency-Key": "first"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"{url}/{second}",
            json=bodies[second],
            headers={**headers, "Idempotency-Key": "second"},
        ).status_code
        == 409
    )


def test_create_writes_audit_outbox_and_idempotency(client, create_request, session_factory):
    response = create_request()
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(ApprovalRequest)) == 1
        assert db.scalar(select(func.count()).select_from(AuditLog)) == 1
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 1
        assert db.scalar(select(func.count()).select_from(IdempotencyKey)) == 1
        assert db.scalar(select(AuditLog.action)) == "create"
        assert db.scalar(select(OutboxEvent.event_type)) == "approval_request.created"
    assert response.status_code == 201


@pytest.mark.parametrize("action", ["approve", "reject", "cancel"])
def test_decision_writes_audit_and_outbox(client, headers, create_request, session_factory, action):
    request_id = create_request().json()["id"]
    body = {"comment": "fine"} if action == "approve" else {"reason": "reason"}
    client.post(
        f"/api/v1/workspaces/ws_1/approval-requests/{request_id}/{action}",
        json=body,
        headers={**headers, "Idempotency-Key": f"decision-{action}"},
    )
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(AuditLog)) == 2
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 2
        event = db.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at.desc())).first()
        expected = {"approve": "approved", "reject": "rejected", "cancel": "cancelled"}[action]
        assert event.event_type == f"approval_request.{expected}"


def test_idempotent_create_replays_without_duplicates(client, headers, payload, session_factory):
    request_headers = {**headers, "Idempotency-Key": "same"}
    first = client.post(
        "/api/v1/workspaces/ws_1/approval-requests", json=payload, headers=request_headers
    )
    second = client.post(
        "/api/v1/workspaces/ws_1/approval-requests", json=payload, headers=request_headers
    )
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(ApprovalRequest)) == 1
        assert db.scalar(select(func.count()).select_from(AuditLog)) == 1
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 1


def test_idempotent_decision_replays_without_duplicates(
    client, headers, create_request, session_factory
):
    request_id = create_request().json()["id"]
    url = f"/api/v1/workspaces/ws_1/approval-requests/{request_id}/approve"
    decision_headers = {**headers, "Idempotency-Key": "same-decision"}
    first = client.post(url, json={"comment": "yes"}, headers=decision_headers)
    second = client.post(url, json={"comment": "yes"}, headers=decision_headers)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    with session_factory() as db:
        assert db.scalar(select(func.count()).select_from(AuditLog)) == 2
        assert db.scalar(select(func.count()).select_from(OutboxEvent)) == 2


def test_idempotency_conflict(client, headers, payload):
    request_headers = {**headers, "Idempotency-Key": "collision"}
    client.post("/api/v1/workspaces/ws_1/approval-requests", json=payload, headers=request_headers)
    response = client.post(
        "/api/v1/workspaces/ws_1/approval-requests",
        json={**payload, "title": "Different"},
        headers=request_headers,
    )
    assert response.status_code == 409


def test_idempotency_key_required(client, headers, payload):
    response = client.post(
        "/api/v1/workspaces/ws_1/approval-requests", json=payload, headers=headers
    )
    assert response.status_code == 400


@pytest.mark.parametrize("field", ["token", "secret", "providerPayload", "signedUrl"])
def test_sensitive_extra_fields_forbidden(client, headers, payload, field):
    response = client.post(
        "/api/v1/workspaces/ws_1/approval-requests",
        json={**payload, field: "should-not-enter"},
        headers={**headers, "Idempotency-Key": field},
    )
    assert response.status_code == 422


def test_reviewers_must_not_be_empty(client, headers, payload):
    response = client.post(
        "/api/v1/workspaces/ws_1/approval-requests",
        json={**payload, "reviewerUserIds": []},
        headers={**headers, "Idempotency-Key": "empty"},
    )
    assert response.status_code == 422


def test_decision_permission(client, headers, create_request):
    request_id = create_request().json()["id"]
    limited = {
        **headers,
        "X-Permissions": "approval:read",
        "Idempotency-Key": "denied",
    }
    assert (
        client.post(
            f"/api/v1/workspaces/ws_1/approval-requests/{request_id}/approve",
            json={"comment": "no"},
            headers=limited,
        ).status_code
        == 403
    )


def test_audit_text_is_sanitized(client, headers, create_request, session_factory):
    request_id = create_request().json()["id"]
    client.post(
        f"/api/v1/workspaces/ws_1/approval-requests/{request_id}/reject",
        json={"reason": "email person@example.com token=abc https://provider.test/x"},
        headers={**headers, "Idempotency-Key": "sanitize"},
    )
    with session_factory() as db:
        reason = db.scalars(select(AuditLog.reason).where(AuditLog.action == "reject")).one()
    assert "example.com" not in reason
    assert "abc" not in reason
    assert "provider.test" not in reason
