"""Public document collection contracts."""
from typing import Annotated
from uuid import UUID
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

CollectionIds = Annotated[list[UUID], Field(max_length=100),
                          AfterValidator(lambda ids: sorted(set(ids)))]


class CollectionListInput(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    name_contains: str = Field(default='', max_length=512)
    limit: int = Field(default=25, ge=1, le=100, strict=True)
    cursor: str | None = Field(default=None, pattern=r'^[A-Za-z0-9_-]{43}$')


class Collection(BaseModel):
    collection_id: UUID
    name: str


class CollectionListResult(BaseModel):
    results: list[Collection]
    next_cursor: str | None = None
