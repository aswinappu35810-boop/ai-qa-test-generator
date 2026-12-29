"""Shapes shared by the generator, the edit form and the code builder."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class ApiRequest(BaseModel):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str = Field(description="Path only, starting with /, such as /api/login")
    body: str = Field(description="Raw request body, usually a JSON document. Empty string for no body.")

    @field_validator("path")
    @classmethod
    def path_stays_on_the_target(cls, value: str) -> str:
        # Gemini sometimes writes " /api/login" or "\\/api\\/login". The meaning is clear, and
        # rejecting one path throws away the whole suite.
        value = value.strip().replace("\\/", "/")
        # The host comes from BASE_URL only, so a test can never name another server.
        if not value.startswith("/") or value.startswith("//") or any(c.isspace() or c == "\\" for c in value):
            raise ValueError("path must start with a single / and contain no spaces or backslashes")
        return value


class SetupStep(ApiRequest):
    expected_status: int = Field(ge=100, le=599)


class CheckedRequest(ApiRequest):
    expected_status: int = Field(ge=100, le=599)
    expected_text: list[str] = Field(description="Exact strings the response body must contain")
    expected_keys: list[str] = Field(description="Top-level JSON keys the response must have")


class GeneratedCase(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    preconditions: str
    steps: list[str] = Field(min_length=1)
    expected_result: str = Field(min_length=1)
    type: Literal["positive", "negative", "boundary"]
    setup: list[SetupStep] = Field(description="Requests that create the preconditions, in order")
    request: CheckedRequest


class GeneratedSuite(BaseModel):
    test_cases: list[GeneratedCase] = Field(min_length=1)
