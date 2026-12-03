"""Explicit author actions; model tasks launch only after their inputs commit."""
import json
import re

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ...novel_workspace_models import ChapterPlanContent, WorkspaceSettings
from ...storage import Storage, StoragePayloadError
from ...storage_parts.novel_workspace import NovelWorkspaceConflictError, NovelWorkspaceNotFoundError
from ...storage_parts.novel_workspace_import import import_workspace
from ...storage_parts.workspace_acceptance import SqliteAcceptanceRepository
from .workspace_acceptance import AcceptTextCommand, AcceptWorkspaceText
from ...storage_parts.workspace_task_creation import SqliteTaskCreationRepository
from .workspace_task_creation import CreateTaskCommand, CreateWorkspaceTask
from .workspace_execution import WorkspaceExecutor, FactResult


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class CreateWorkspace(RequestModel):
    title: str = Field(min_length=1, max_length=120)


class RevisionRequest(RequestModel):
    expected_revision: int = Field(ge=0)


class UpdateWorkspace(RevisionRequest):
    title: str = Field(min_length=1, max_length=120)
    settings: WorkspaceSettings


class CreateChapter(RevisionRequest):
    title: str = Field(min_length=1, max_length=120)


class SavePlan(RevisionRequest):
    content: ChapterPlanContent


class SelectPlan(RevisionRequest):
    plan_id: str


class SaveText(RevisionRequest):
    title: str = Field(min_length=1, max_length=120)
    body: str = Field(max_length=20000)


class AcceptText(RevisionRequest):
    version_id: str
    plan_id: str | None = None
    request_key: str = Field(min_length=1, max_length=120)


class RestoreText(RevisionRequest):
    version_id: str
    restore_plan: bool = False


class ImportChoice(RequestModel):
    chapter_id: str
    plan_source: str = Field(pattern="^(editor|canvas)$")
    adopt_current: bool


class ImportWorkspace(RequestModel):
    fingerprint: str
    choices: list[ImportChoice]


class ModelTaskRequest(RevisionRequest):
    request_key: str = Field(min_length=1, max_length=120)
    instruction: str = Field(default='', max_length=4000)
    review_id: str | None = None


class CorrectFacts(RevisionRequest):
    acceptance_id: str
    expected_fact_id: str | None = None
    content: FactResult


def register_workspace_routes(app: FastAPI, storage: Storage, llm):
    prefix = "/api/novel/v2"
    executor = WorkspaceExecutor(storage, llm)
    acceptance = AcceptWorkspaceText(SqliteAcceptanceRepository(storage))
    task_creation = CreateWorkspaceTask(SqliteTaskCreationRepository(storage))
    executor.install_lifespan(app)
    app.state.workspace_executor = executor

    def call(operation):
        try:
            return operation()
        except NovelWorkspaceNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except NovelWorkspaceConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except (StoragePayloadError, ValidationError) as exc:
            raise HTTPException(422, str(exc)) from exc

    def mutate(owner, project, operation):
        def execute():
            with storage.transaction():
                operation()
                return storage.get_novel_workspace(owner, project)
        return call(execute)

    @app.middleware("http")
    async def protect_migrated_legacy(request, call_next):
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            match = re.match(r"^/api/novel/(projects|chapters|versions)/([^/]+)(?:/|$)", request.url.path)
            if match:
                kind, identifier = match.groups()
                with storage.connect() as conn:
                    project_id = identifier
                    if kind != "projects":
                        table = "novel_chapters" if kind == "chapters" else "novel_versions"
                        row = conn.execute(f"SELECT project_id FROM {table} WHERE id = ?", (identifier,)).fetchone()
                        project_id = row[0] if row else ""
                    migrated = conn.execute("SELECT 1 FROM novel_v2_imports WHERE source_project_id = ?", (project_id,)).fetchone()
                if migrated:
                    return JSONResponse(status_code=409, content={"detail": "作品已迁移，请在新写作工作区继续编辑"})
        return await call_next(request)

    @app.get(prefix + "/projects")
    def projects(visitor_id: str = Query(min_length=1)):
        return storage.list_novel_workspaces(visitor_id)

    @app.post(prefix + "/projects")
    def create(payload: CreateWorkspace, visitor_id: str = Query(min_length=1)):
        return call(lambda: storage.create_novel_workspace(visitor_id, payload.title))

    @app.get(prefix + "/projects/{project_id}")
    def get(project_id: str, visitor_id: str = Query(min_length=1)):
        return call(lambda: storage.get_novel_workspace(visitor_id, project_id))

    @app.patch(prefix + "/projects/{project_id}")
    def update(project_id: str, payload: UpdateWorkspace, visitor_id: str = Query(min_length=1)):
        return call(lambda: storage.update_novel_workspace(visitor_id, project_id, payload.title, payload.settings.model_dump(), expected_revision=payload.expected_revision))

    @app.post(prefix + "/projects/{project_id}/chapters")
    def chapter(project_id: str, payload: CreateChapter, visitor_id: str = Query(min_length=1)):
        return mutate(visitor_id, project_id, lambda: storage.create_novel_workspace_chapter(visitor_id, project_id, payload.title, expected_revision=payload.expected_revision))

    chapter_prefix = prefix + "/projects/{project_id}/chapters/{chapter_id}"

    @app.post(chapter_prefix + "/plans")
    def plan(project_id: str, chapter_id: str, payload: SavePlan, visitor_id: str = Query(min_length=1)):
        return mutate(visitor_id, project_id, lambda: storage.save_novel_workspace_plan(visitor_id, project_id, chapter_id, payload.content.model_dump(), expected_revision=payload.expected_revision))

    @app.post(chapter_prefix + "/plan-selection")
    def select(project_id: str, chapter_id: str, payload: SelectPlan, visitor_id: str = Query(min_length=1)):
        return mutate(visitor_id, project_id, lambda: storage.select_novel_workspace_plan(visitor_id, project_id, chapter_id, payload.plan_id, expected_revision=payload.expected_revision))

    @app.post(chapter_prefix + "/versions")
    def text(project_id: str, chapter_id: str, payload: SaveText, visitor_id: str = Query(min_length=1)):
        return mutate(visitor_id, project_id, lambda: storage.save_novel_workspace_text(visitor_id, project_id, chapter_id, payload.title, payload.body, expected_revision=payload.expected_revision))

    @app.get(chapter_prefix + "/history")
    def history(project_id: str, chapter_id: str, visitor_id: str = Query(min_length=1)):
        return call(lambda: storage.list_novel_workspace_history(visitor_id, project_id, chapter_id))

    @app.post(chapter_prefix + "/acceptance")
    async def accept(project_id: str, chapter_id: str, payload: AcceptText, visitor_id: str = Query(min_length=1)):
        command = AcceptTextCommand(owner_id=visitor_id, project_id=project_id, chapter_id=chapter_id, **payload.model_dump())
        result = mutate(visitor_id, project_id, lambda: acceptance.execute(command))
        head = next(c for c in result['chapters'] if c['id'] == chapter_id)
        if head['fact_task'] and head['fact_task']['status'] == 'queued':
            executor.launch(visitor_id, head['fact_task']['id'])
        return result

    @app.post(chapter_prefix + '/model-tasks/{kind}')
    async def model_task(project_id: str, chapter_id: str, kind: str, payload: ModelTaskRequest, visitor_id: str = Query(min_length=1)):
        command = CreateTaskCommand(visitor_id, project_id, chapter_id, kind, **payload.model_dump())
        task = call(lambda: task_creation.execute(command))
        if task['status'] == 'queued':
            executor.launch(visitor_id, task['id'])
        return task

    @app.post(chapter_prefix + '/fact-tasks')
    async def fact_task(project_id: str, chapter_id: str, payload: RevisionRequest, visitor_id: str = Query(min_length=1)):
        task = call(lambda: storage.retry_workspace_facts(visitor_id, project_id, chapter_id, expected_revision=payload.expected_revision))
        if task['status'] == 'queued':
            executor.launch(visitor_id, task['id'])
        return task

    @app.get(chapter_prefix + '/activity')
    def activity(project_id: str, chapter_id: str, visitor_id: str = Query(min_length=1)):
        return call(lambda: storage.workspace_activity(visitor_id, project_id, chapter_id))

    @app.post(chapter_prefix + '/facts-correction')
    def correct_facts(project_id: str, chapter_id: str, payload: CorrectFacts, visitor_id: str = Query(min_length=1)):
        expected = {'expected_fact_id': payload.expected_fact_id} if 'expected_fact_id' in payload.model_fields_set else {}
        return call(lambda: storage.correct_workspace_facts(visitor_id, project_id, chapter_id, payload.acceptance_id, payload.content.model_dump(), expected_revision=payload.expected_revision, **expected))

    @app.get(prefix + '/tasks/{task_id}')
    def task_status(task_id: str, visitor_id: str = Query(min_length=1)):
        return call(lambda: storage.workspace_task(visitor_id, task_id))

    @app.post(prefix + '/tasks/{task_id}/cancel')
    async def cancel_task(task_id: str, visitor_id: str = Query(min_length=1)):
        return call(lambda: executor.cancel(visitor_id, task_id))

    @app.post(chapter_prefix + "/restore")
    def restore(project_id: str, chapter_id: str, payload: RestoreText, visitor_id: str = Query(min_length=1)):
        return mutate(visitor_id, project_id, lambda: storage.restore_novel_workspace_text(visitor_id, project_id, chapter_id, **payload.model_dump()))

    @app.get(prefix + "/legacy-projects")
    def legacy_list(visitor_id: str = Query(min_length=1)):
        with storage.connect() as conn:
            return [dict(row) for row in conn.execute("SELECT id, title FROM novel_projects WHERE visitor_id = ? AND status != 'archived' AND id NOT IN (SELECT source_project_id FROM novel_v2_imports) ORDER BY updated_at DESC", (visitor_id,))]

    @app.get(prefix + "/legacy-projects/{project_id}/preview")
    def preview(project_id: str, visitor_id: str = Query(min_length=1)):
        return call(lambda: storage.preview_novel_workspace_migration(visitor_id, project_id))

    @app.post(prefix + "/legacy-projects/{project_id}/import")
    def migrate(project_id: str, payload: ImportWorkspace, visitor_id: str = Query(min_length=1)):
        return call(lambda: import_workspace(storage, visitor_id, project_id, payload.fingerprint, [c.model_dump() for c in payload.choices]))

    @app.get(prefix + "/projects/{project_id}/source-archive")
    def archive(project_id: str, visitor_id: str = Query(min_length=1)):
        def read():
            with storage.connect() as conn:
                storage._nw_project(conn, visitor_id, project_id)
                row = conn.execute("SELECT source_json FROM novel_v2_imports WHERE target_project_id = ?", (project_id,)).fetchone()
                return json.loads(row[0]) if row else None
        return call(read)
