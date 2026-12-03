import { request } from "../../../lib/apiClient";
import type { Workspace, ProjectListItem, History, MigrationPreview, Activity, ModelTask } from "./types";

export function workspaceApi(owner: string) {
  const call = <T>(path: string, method = "GET", payload?: unknown) => request<T>(
    `/api/novel/v2${path}?visitor_id=${encodeURIComponent(owner)}`,
    { method, ...(payload === undefined ? {} : { body: JSON.stringify(payload) }) }, { showServerDetail: true });
  return {
    list: () => call<ProjectListItem[]>("/projects"),
    create: (title: string) => call<Workspace>("/projects", "POST", { title }),
    get: (id: string) => call<Workspace>(`/projects/${id}`),
    update: (id: string, payload: unknown) => call<Workspace>(`/projects/${id}`, "PATCH", payload),
    addChapter: (id: string, payload: unknown) => call<Workspace>(`/projects/${id}/chapters`, "POST", payload),
    act: (project: string, chapter: string, action: string, payload: unknown) => call<Workspace>(`/projects/${project}/chapters/${chapter}/${action}`, "POST", payload),
    history: (project: string, chapter: string) => call<History>(`/projects/${project}/chapters/${chapter}/history`),
    legacy: () => call<ProjectListItem[]>("/legacy-projects"),
    preview: (id: string) => call<MigrationPreview>(`/legacy-projects/${id}/preview`),
    migrate: (id: string, payload: unknown) => call<Workspace>(`/legacy-projects/${id}/import`, "POST", payload),
    archive: (id: string) => call<unknown>(`/projects/${id}/source-archive`),
    activity: (project: string, chapter: string) => call<Activity>(`/projects/${project}/chapters/${chapter}/activity`),
    task: (project: string, chapter: string, action: string, payload: unknown) => call<ModelTask>(`/projects/${project}/chapters/${chapter}/${action}`, "POST", payload),
    cancel: (id: string) => call<ModelTask>(`/tasks/${id}/cancel`, "POST", {}),
  };
}
