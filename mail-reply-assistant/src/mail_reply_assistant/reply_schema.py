"""Pydantic model for the reply JSON written by Claude Code into replies/."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_file: str
    original_message_id: str
    requires_reply: bool
    risk_level: Literal["low", "medium", "high"]
    category: str
    should_create_draft: bool
    reason: str
    missing_information: list[str] = Field(default_factory=list)
    to: str
    subject: str
    body: str
