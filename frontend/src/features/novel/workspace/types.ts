export type Plan = {
  completion_mode?: "legacy" | "conditions";
  goal: string; end_state: string; requirements: { id: string; text: string }[];
  boundaries: string[]; sequence: string[];
  scenes: { id: string; location: string; pov: string; participants: string[]; purpose: string; end_state: string }[];
  writing: { target_length: number; style: string; pov: string }; material_refs: string[];
};
export type Settings = { protagonist: string; worldview: string; outline: string; style: string; target_length: number };
export type PlanRevision = { id: string; content: Plan; origin_id: string | null; revision: number };
export type TextVersion = { id: string; title: string; body: string; plan_id: string | null; source: string; created_at: string; origin_id: string | null };
export type Chapter = {
  id: string; title: string; chapter_order: number; candidate_plan: PlanRevision | null; selected_plan: PlanRevision | null;
  candidate_plan_id: string | null; selected_plan_id: string | null;
  working_version: TextVersion | null; accepted_version: TextVersion | null;
  working_version_id: string | null; accepted_version_id: string | null; acceptance_id: string | null;
  dependency_status: "current" | "stale"; plan_stale: boolean;
  candidate_plan_stale?: boolean; working_version_stale?: boolean;
  fact_task: { id: string; status: string } | null;
};
export type Workspace = { id: string; owner_id: string; title: string; revision: number; settings_revision: number;
  settings: Settings; chapters: Chapter[]; origin: { project_id: string; session_id: string; chapter_map: Record<string, string> } | null };
export type ProjectListItem = { id: string; title: string };
export type History = { plans: PlanRevision[]; versions: TextVersion[] };
export type ContextSource = { chapter_order: number; title: string; version_id: string; has_body: boolean;
  body_characters: number; has_facts: boolean; fact_count: number; fact_snapshot_id?: string | null; facts_omitted_reason: string };
export type ModelTask = { id: string; kind: string; status: string; attempts: number; error: { message?: string }; context_sources?: ContextSource[] | null;
  result: { version_id?: string; incomplete_body?: string }; events: { step: string; at: string }[] };
export type Review = { id: string; version_id: string; plan_id: string; stale: boolean;
  content: { status: string; targets?: { id: string; text: string }[]; checks: { id: string; verdict: string; explanation: string; evidence: string[]; suggestion: string }[] } };
export type FactEvidence = { text: string; start?: number | null; end?: number | null };
export type Fact = { category: string; subject: string; statement: string; evidence: string | FactEvidence[] };
export type FactSnapshot = { id: string; acceptance_id: string; version_id: string; stale: boolean;
  confirmation_status?: "candidate" | "confirmed"; content: { facts: Fact[] } };
export type Activity = { tasks: ModelTask[]; reviews: Review[]; facts: FactSnapshot[]; working_version_id?: string | null };
export type EditorDraft = { plan: Plan; title: string; body: string };
export type CachedDraft = { version: 2; base: string; draft: EditorDraft };
export type MigrationPreview = {
  project_id: string; source_fingerprint: string; chapter_count: number; version_count: number;
  issues: { location: string; reason: string }[];
  chapters: { chapter_id: string; chapter_order: number; body_characters: number; current_body: string; conflicts: string[];
    plan_sources: { editor_goal: string; editor_scene_card: Record<string, unknown>; canvas_chapters: Record<string, unknown>[]; canvas_scenes: Record<string, unknown>[] } }[];
};
export const emptyPlan = (length = 1800): Plan => ({ completion_mode: "conditions", goal: "", end_state: "", requirements: [], boundaries: [], sequence: [], scenes: [], writing: { target_length: length, style: "", pov: "" }, material_refs: [] });
export const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value));
export function editorSeed(project: Workspace, chapter: Chapter): EditorDraft {
  return { plan: clone((chapter.candidate_plan || chapter.selected_plan)?.content || emptyPlan(project.settings.target_length)),
    title: chapter.working_version?.title || chapter.title, body: chapter.working_version?.body || "" };
}
export function draftBase(project: Workspace, chapter: Chapter) {
  return JSON.stringify([project.settings_revision, chapter.candidate_plan_id, chapter.selected_plan_id, chapter.working_version_id]);
}
