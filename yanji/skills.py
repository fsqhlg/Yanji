"""Snapshot only the selected, server-owned skill; an existing task keeps its policy."""

import json
from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator

from .contracts import MAX_READS, Strict


class Guide(Strict):
    name: str
    description: str
    instruction: str = Field(min_length=1, max_length=300)
    min_sources: int = Field(ge=1, le=MAX_READS)
    target: int = Field(ge=1, le=MAX_READS)

    @model_validator(mode="after")
    def bounds(self):
        if self.target < self.min_sources:
            raise ValueError("target must cover min_sources")
        return self


@lru_cache
def skill(key):
    if key not in ("brief", "compare"):
        raise ValueError("unknown skill")
    path = Path(__file__).with_name("skills") / (key + ".json")
    return Guide.model_validate(json.loads(path.read_text("utf-8"))).model_dump()
