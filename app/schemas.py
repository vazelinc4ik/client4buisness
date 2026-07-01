from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class SourceType(StrEnum):
    publication = "publication"
    scenario = "scenario"
    edit = "edit"
    external = "external"


class ApprovalStatus(StrEnum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    cancelled = "cancelled"


class ApprovalCreate(StrictModel):
    source_type: SourceType = Field(alias="sourceType")
    source_id: str = Field(alias="sourceId", min_length=1, max_length=255)
    title: str = Field(min_length=1, max_length=500)
    description: str | None = Field(default=None, max_length=5000)
    reviewer_user_ids: list[str] = Field(alias="reviewerUserIds", min_length=1, max_length=100)

    @field_validator("reviewer_user_ids")
    @classmethod
    def valid_reviewers(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError("reviewer user ids must not be blank")
        if len(values) != len(set(values)):
            raise ValueError("reviewer user ids must be unique")
        return values


class ApproveInput(StrictModel):
    comment: str | None = Field(default=None, max_length=5000)


class ReasonInput(StrictModel):
    reason: str = Field(min_length=1, max_length=5000)


class ApprovalResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)
    id: str
    workspace_id: str = Field(alias="workspaceId")
    source_type: SourceType = Field(alias="sourceType")
    source_id: str = Field(alias="sourceId")
    title: str
    description: str | None
    reviewer_user_ids: list[str] = Field(alias="reviewerUserIds")
    status: ApprovalStatus
    created_by_user_id: str = Field(alias="createdByUserId")
    decided_by_user_id: str | None = Field(alias="decidedByUserId")
    decision_comment: str | None = Field(alias="decisionComment")
    decision_reason: str | None = Field(alias="decisionReason")
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")
    decided_at: datetime | None = Field(alias="decidedAt")


class ApprovalList(BaseModel):
    items: list[ApprovalResponse]
    limit: int
    offset: int
