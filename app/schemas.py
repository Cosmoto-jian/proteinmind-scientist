from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, EmailStr, Field, StringConstraints

from app.models import DEFAULT_MODEL


class SubmissionIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    email: EmailStr
    organization: str | None = Field(default=None, max_length=120)
    role: str | None = Field(default=None, max_length=40)
    interest: str | None = Field(default=None, max_length=40)
    message: str | None = Field(default=None, max_length=1000)
    consent: Literal[True]
    website: str = ""


SESSION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"


class ChatIn(BaseModel):
    model: str = Field(default=DEFAULT_MODEL, min_length=1, max_length=128)
    session_id: str | None = Field(default=None, pattern=SESSION_PATTERN)
    message: str = Field(min_length=1, max_length=4000)


class CancelIn(BaseModel):
    session_id: str = Field(pattern=SESSION_PATTERN)
