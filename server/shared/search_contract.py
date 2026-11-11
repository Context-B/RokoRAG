"""Shared search controls and public coverage metadata."""
from uuid import UUID
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from shared.document_filters import Extensions
from shared.collections import CollectionIds

ExcludedDocuments = Annotated[list[UUID], Field(max_length=1000)]
ExcerptLimit = Annotated[int, Field(ge=1, le=50, strict=True)]
TokenBudget = Annotated[int, Field(ge=1000, le=32000, strict=True)]


class SearchControls(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=4000)
    limit: ExcerptLimit = 10
    max_tokens: TokenBudget = 8000
    max_excerpts_per_document: ExcerptLimit = 2
    extensions: Extensions = Field(default_factory=list)
    collection_ids: CollectionIds = Field(default_factory=list)
    exclude_document_ids: ExcludedDocuments = Field(default_factory=list)

    @field_validator('exclude_document_ids')
    @classmethod
    def unique_ids(cls, values):
        return list(dict.fromkeys(values))


class SearchCoverage(BaseModel):
    returned_excerpts: int = 0
    returned_documents: int = 0
    text_tokens: int = 0
    token_encoding: str = 'cl100k_base'
    limit: int = 10
    max_tokens: int = 8000
    max_excerpts_per_document: int = 2
    limiting_reasons: list[Literal['excerpt_limit', 'token_budget', 'per_document_cap', 'candidate_limit']] = Field(default_factory=list)
