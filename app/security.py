import re
from dataclasses import dataclass
from typing import Annotated

from fastapi import Header, HTTPException, status

SENSITIVE_KEY = re.compile(
    r"(secret|token|password|email|storage.?key|signed.?url|provider.?url|provider.?payload)",
    re.IGNORECASE,
)


def sanitize(value):
    if isinstance(value, dict):
        return {
            key: ("[REDACTED]" if SENSITIVE_KEY.search(str(key)) else sanitize(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [sanitize(item) for item in value]
    return value


@dataclass(frozen=True)
class Principal:
    workspace_id: str
    user_id: str
    permissions: frozenset[str]


def authenticate(
    x_workspace_id: Annotated[str | None, Header()] = None,
    x_user_id: Annotated[str | None, Header()] = None,
    x_permissions: Annotated[str | None, Header()] = None,
) -> Principal:
    if not x_workspace_id or not x_user_id or x_permissions is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Missing authentication headers")
    permissions = frozenset(part.strip() for part in x_permissions.split(",") if part.strip())
    return Principal(x_workspace_id, x_user_id, permissions)


def authorize(principal: Principal, workspace_id: str, permission: str) -> None:
    if principal.workspace_id != workspace_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Workspace access denied")
    if permission not in principal.permissions:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Permission denied")
