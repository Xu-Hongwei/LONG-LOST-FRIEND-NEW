"""Read contracts for v2 HTTP responses, independent of write-time business rules.

Routes exclude unset fields: old immutable snapshots must not acquire new defaults.
Opaque JSON is limited to frozen inputs/requests and legacy source records.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue


class ResponseModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class PlanRequirement(ResponseModel):
    id: str
    text: str


class PlanScene(ResponseModel):
    id: str
    location: str
    pov: str
    participants: list[str]
    purpose: str
    end_state: str


class PlanWriting(ResponseModel):
    target_length: int
    style: str
    pov: str


class Plan(ResponseModel):
    completion_mode: Literal['legacy', 'conditions'] = 'legacy'
    goal: str
    end_state: str
    requirements: list[PlanRequirement]
    boundaries: list[str]
    sequence: list[str]
    scenes: list[PlanScene]
    writing: PlanWriting
    material_refs: list[str]


class Settings(ResponseModel):
    protagonist: str
    worldview: str
    outline: str
    style: str
    target_length: int


class SettingsBasis(ResponseModel):
    settings_revision: int


class ChapterBasis(ResponseModel):
    chapter_id: str
    acceptance_id: str | None
    fact_revision: int = 0


Basis = list[SettingsBasis | ChapterBasis]


class PlanRevision(ResponseModel):
    id: str
    chapter_id: str
    revision: int
    content: Plan
    basis: Basis
    source: str
    origin_id: str | None
    created_at: str


class TextVersion(ResponseModel):
    id: str
    chapter_id: str
    title: str
    body: str
    plan_id: str | None
    basis: Basis
    source: str
    origin_id: str | None
    created_at: str
    legacy_version_id: str | None


class Acceptance(ResponseModel):
    id: str
    chapter_id: str
    version_id: str
    plan_id: str | None
    basis: Basis
    request_key: str
    request: dict[str, JsonValue]
    created_at: str
    review_id: str | None


class TaskResult(ResponseModel):
    version_id: str = ''
    report_id: str = ''
    incomplete_body: str = ''


class TaskError(ResponseModel):
    code: str = ''
    message: str = ''


class TaskEvent(ResponseModel):
    step: str
    at: str


class TaskRecord(ResponseModel):
    id: str
    chapter_id: str
    acceptance_id: str | None
    kind: Literal['generate', 'review', 'revise', 'extract_facts', 'correct_facts']
    status: Literal['queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted', 'superseded']
    request_key: str | None
    request: dict[str, JsonValue]
    result: TaskResult
    error: TaskError
    events: list[TaskEvent]
    attempts: int
    created_at: str
    updated_at: str


class ModelTask(TaskRecord):
    input: dict[str, JsonValue]
    # The original idempotent replay and chapter outbox omit the join column.
    project_id: str | None = None


class ContextSource(ResponseModel):
    chapter_order: int
    title: str
    version_id: str
    has_body: bool
    body_characters: int
    has_facts: bool
    fact_count: int
    fact_snapshot_id: str | None
    facts_omitted_reason: str


class ActivityTask(TaskRecord):
    context_sources: list[ContextSource] | None


class ReviewCheck(ResponseModel):
    id: str
    verdict: Literal['passed', 'needs_changes', 'unavailable']
    explanation: str
    evidence: list[str]
    suggestion: str


class ReportContent(ResponseModel):
    # Added by evidence-reference protocols; older and manual reports omit them.
    protocol_version: int = 1
    source_body_sha256: str = ''


class ReviewContent(ReportContent):
    status: Literal['passed', 'needs_changes', 'unavailable']
    checks: list[ReviewCheck]
    targets: list[PlanRequirement] = []


class FactEvidence(ResponseModel):
    text: str
    start: int | None = None
    end: int | None = None


class Fact(ResponseModel):
    category: Literal['event', 'knowledge', 'open_thread']
    subject: str
    statement: str
    evidence: str | list[FactEvidence]


class FactContent(ReportContent):
    facts: list[Fact]


class Report(ResponseModel):
    id: str
    chapter_id: str
    task_id: str
    version_id: str
    plan_id: str | None
    acceptance_id: str | None
    basis: Basis
    created_at: str
    stale: bool


class Review(Report):
    content: ReviewContent


class FactSnapshot(Report):
    confirmation_status: Literal['candidate', 'confirmed']
    content: FactContent


class Chapter(ResponseModel):
    id: str
    project_id: str
    chapter_order: int
    title: str
    candidate_plan_id: str | None
    selected_plan_id: str | None
    working_version_id: str | None
    accepted_version_id: str | None
    acceptance_id: str | None
    dependency_status: Literal['current', 'stale']
    fact_revision: int
    candidate_plan: PlanRevision | None
    selected_plan: PlanRevision | None
    working_version: TextVersion | None
    accepted_version: TextVersion | None
    plan_stale: bool
    candidate_plan_stale: bool
    working_version_stale: bool
    fact_task: ModelTask | None


class WorkspaceOrigin(ResponseModel):
    project_id: str
    session_id: str
    chapter_map: dict[str, str]


class Workspace(ResponseModel):
    id: str
    owner_id: str
    title: str
    revision: int
    settings_revision: int
    created_at: str
    settings: Settings
    chapters: list[Chapter]
    origin: WorkspaceOrigin | None


class ProjectListItem(ResponseModel):
    id: str
    title: str


class WorkspaceListItem(ProjectListItem):
    revision: int


class History(ResponseModel):
    plans: list[PlanRevision]
    versions: list[TextVersion]
    acceptances: list[Acceptance]


class Activity(ResponseModel):
    tasks: list[ActivityTask]
    reviews: list[Review]
    facts: list[FactSnapshot]
    working_version_id: str | None


class MigrationIssue(ResponseModel):
    location: str
    reason: str
    characters: int = 0


class MigrationPlanSources(ResponseModel):
    editor_goal: str
    editor_scene_card: dict[str, JsonValue]
    canvas_chapters: list[dict[str, JsonValue]]
    canvas_scenes: list[dict[str, JsonValue]]


class MigrationChapter(ResponseModel):
    chapter_id: str
    chapter_order: int
    body_characters: int
    current_body: str
    body_sha256: str
    version_ids: list[str]
    # Untrusted legacy scene-card JSON is reported verbatim, even if malformed.
    active_version_id: JsonValue
    requires_baseline_selection: bool
    mock_version_ids: list[str]
    plan_sources: MigrationPlanSources
    conflicts: list[str]


class MigrationPreview(ResponseModel):
    project_id: str
    source_revision: int
    source_fingerprint: str
    mode: Literal['preview_only']
    chapter_count: int
    version_count: int
    material_count: int
    chapters: list[MigrationChapter]
    issues: list[MigrationIssue]
    requires_baseline_selection: bool


class SourceArchive(ResponseModel):
    project: dict[str, JsonValue]
    chapters: list[dict[str, JsonValue]]
    versions: list[dict[str, JsonValue]]
    materials: list[dict[str, JsonValue]]
