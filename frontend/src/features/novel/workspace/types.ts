import type { Plan, Workspace, Chapter, Fact } from "./responses.generated";
export type * from "./responses.generated";

// Editing permits an unselected category; only validated facts cross the API.
export type FactDraft = Omit<Fact, "category"> & { category: string };
export type EditorDraft = { plan: Plan; title: string; body: string };
export type CachedDraft = { version: 2; base: string; draft: EditorDraft };

export const emptyPlan = (length = 1800): Plan => ({ completion_mode: "conditions", goal: "", end_state: "", requirements: [], boundaries: [], sequence: [], scenes: [], writing: { target_length: length, style: "", pov: "" }, material_refs: [] });
export const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value));
export function editorSeed(project: Workspace, chapter: Chapter): EditorDraft {
  return { plan: clone((chapter.candidate_plan || chapter.selected_plan)?.content || emptyPlan(project.settings.target_length)),
    title: chapter.working_version?.title || chapter.title, body: chapter.working_version?.body || "" };
}
export function draftBase(project: Workspace, chapter: Chapter) {
  return JSON.stringify([project.settings_revision, chapter.candidate_plan_id, chapter.selected_plan_id, chapter.working_version_id]);
}
