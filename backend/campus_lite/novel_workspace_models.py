"""Canonical chapter plans for the opt-in novel workspace (no runtime fields)."""
from __future__ import annotations
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PlanRequirement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=120)
    text: str = Field(default="", max_length=4000)


class PlanScene(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=120)
    location: str = Field(default="", max_length=2000)
    pov: str = Field(default="", max_length=1000)
    participants: list[str] = Field(default_factory=list, max_length=100)
    purpose: str = Field(default="", max_length=2000)
    end_state: str = Field(default="", max_length=2000)


class PlanWriting(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    target_length: int = Field(default=1800, ge=400, le=6000)
    style: str = Field(default="", max_length=4000)
    pov: str = Field(default="", max_length=1000)


class ChapterPlanContent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    completion_mode: Literal["legacy", "conditions"] = "legacy"
    goal: str = Field(default="", max_length=4000)
    end_state: str = Field(default="", max_length=4000)
    requirements: list[PlanRequirement] = Field(default_factory=list, max_length=100)
    boundaries: list[str] = Field(default_factory=list, max_length=100)
    sequence: list[str] = Field(default_factory=list, max_length=100)
    scenes: list[PlanScene] = Field(default_factory=list, max_length=100)
    writing: PlanWriting = Field(default_factory=PlanWriting)
    material_refs: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def unique_ids(self):
        if self.completion_mode == "conditions" and self.end_state:
            raise ValueError("完成条件模式不单独保存结束状态，请将要求整理到完成条件中")
        for items in (self.requirements, self.scenes):
            ids = [item.id for item in items]
            if any(not key.strip() for key in ids) or len(ids) != len(set(ids)):
                raise ValueError("场景与检查项的编号必须非空且各自唯一")
        return self


def plan_ready(content):
    """Old revisions retain their original contract; new ones require explicit conditions."""
    if not content.get("goal", "").strip():
        return False
    requirements = content.get("requirements", [])
    if any(not item["text"].strip() for item in requirements):
        return False
    if content.get("completion_mode") == "conditions":
        return bool(requirements) and not content.get("end_state")
    return bool(content.get("end_state", "").strip())


class WorkspaceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    protagonist: str = Field(default="", max_length=4000)
    worldview: str = Field(default="", max_length=8000)
    outline: str = Field(default="", max_length=12000)
    style: str = Field(default="", max_length=4000)
    target_length: int = Field(default=1800, ge=400, le=6000)
