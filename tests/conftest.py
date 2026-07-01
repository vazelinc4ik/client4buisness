import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app


@pytest.fixture
def session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    yield factory
    Base.metadata.drop_all(engine)


@pytest.fixture
def client(session_factory):
    def override_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def headers():
    return {
        "X-Workspace-Id": "ws_1",
        "X-User-Id": "usr_actor",
        "X-Permissions": "approval:read,approval:create,approval:decide,approval:cancel",
    }


@pytest.fixture
def payload():
    return {
        "sourceType": "publication",
        "sourceId": "pub_123",
        "title": "Instagram reel draft",
        "description": "Needs final approval",
        "reviewerUserIds": ["usr_1", "usr_2"],
    }


@pytest.fixture
def create_request(client, headers, payload):
    counter = 0

    def create(**overrides):
        nonlocal counter
        counter += 1
        request_headers = {**headers, **overrides.pop("headers", {})}
        body = {**payload, **overrides}
        return client.post(
            "/api/v1/workspaces/ws_1/approval-requests",
            json=body,
            headers={**request_headers, "Idempotency-Key": f"create-{counter}"},
        )

    return create
