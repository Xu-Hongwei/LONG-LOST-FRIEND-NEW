import type { Fact, Plan, Settings } from './types';

export type RevisionRequest = { expected_revision: number };
export type UpdateWorkspaceRequest = RevisionRequest & { title: string; settings: Settings };
export type CreateChapterRequest = RevisionRequest & { title: string };

// Each action has its own payload; the coordinator adds the current revision.
export type ChapterActionPayloads = {
  plans: { content: Plan };
  'plan-selection': { plan_id: string };
  versions: { title: string; body: string };
  acceptance: { version_id: string; plan_id?: string | null; request_key: string };
  restore: { version_id: string; restore_plan: boolean };
  'facts-correction': { acceptance_id: string; expected_fact_id?: string | null; content: { facts: Fact[] } };
};
export type ChapterAction = keyof ChapterActionPayloads;
export type ChapterRequest<A extends ChapterAction> = ChapterActionPayloads[A] & RevisionRequest;
export type MigrationChoice = { plan_source: 'editor' | 'canvas'; adopt_current: boolean };
export type MigrationRequest = { fingerprint: string; choices: (MigrationChoice & { chapter_id: string })[] };

type StartModelTask = RevisionRequest & { request_key: string };
export type TaskRequests = {
  'fact-tasks': RevisionRequest;
  'model-tasks/generate': StartModelTask & { instruction?: ''; review_id?: null };
  'model-tasks/review': StartModelTask & { instruction?: ''; review_id?: null };
  'model-tasks/revise': StartModelTask & { instruction: string; review_id: string };
};
export type TaskAction = keyof TaskRequests;
