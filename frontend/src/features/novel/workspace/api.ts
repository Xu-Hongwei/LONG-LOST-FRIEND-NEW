import { request } from "../../../lib/apiClient";
import type { Workspace, ProjectListItem, WorkspaceListItem, SourceArchive, History, MigrationPreview, Activity, ModelTask } from "./types";
import type { ChapterAction, ChapterRequest, CreateChapterRequest, MigrationRequest, UpdateWorkspaceRequest, TaskAction, TaskRequests } from './commands';

export function workspaceApi(owner: string) {
  const call = <T>(path: string, method = "GET", payload?: unknown) => request<T>(
    `/api/novel/v2${path}?visitor_id=${encodeURIComponent(owner)}`,
    { method, ...(payload === undefined ? {} : { body: JSON.stringify(payload) }) }, { showServerDetail: true });
  return {
    list: () => call<WorkspaceListItem[]>("/projects"),
    create: (title: string) => call<Workspace>("/projects", "POST", { title }),
    get: (id: string) => call<Workspace>(`/projects/${id}`),
    update: (id: string, payload: UpdateWorkspaceRequest) => call<Workspace>(`/projects/${id}`, "PATCH", payload),
    addChapter: (id: string, payload: CreateChapterRequest) => call<Workspace>(`/projects/${id}/chapters`, "POST", payload),
    act: <A extends ChapterAction>(project: string, chapter: string, action: A, payload: ChapterRequest<A>) => call<Workspace>(`/projects/${project}/chapters/${chapter}/${action}`, "POST", payload),
    history: (project: string, chapter: string) => call<History>(`/projects/${project}/chapters/${chapter}/history`),
    legacy: () => call<ProjectListItem[]>("/legacy-projects"),
    preview: (id: string) => call<MigrationPreview>(`/legacy-projects/${id}/preview`),
    migrate: (id: string, payload: MigrationRequest) => call<Workspace>(`/legacy-projects/${id}/import`, "POST", payload),
    archive: (id: string) => call<SourceArchive | null>(`/projects/${id}/source-archive`),
    activity: (project: string, chapter: string) => call<Activity>(`/projects/${project}/chapters/${chapter}/activity`),
    task: <A extends TaskAction>(project: string, chapter: string, action: A, payload: TaskRequests[A]) => call<ModelTask>(`/projects/${project}/chapters/${chapter}/${action}`, "POST", payload),
    cancel: (id: string) => call<ModelTask>(`/tasks/${id}/cancel`, "POST", {}),
  };
}
