import { ref, type Ref } from "vue";
import { workspaceApi } from "./api";
import type { MigrationPreview, ProjectListItem } from "./types";

type Choice = { plan_source: string; adopt_current: boolean };
export function useWorkspaceMigration(options: {
  owner: Ref<string>; busy: Ref<boolean>; error: Ref<string>; notice: Ref<string>;
  begin: () => () => boolean; capture: () => () => boolean; canLeave: () => boolean;
  importProject: (id: string, payload: { fingerprint: string; choices: (Choice & { chapter_id: string })[] }) => Promise<boolean>;
}, makeApi = workspaceApi) {
  const { owner, busy, error, notice } = options;
  const legacyProjects = ref<ProjectListItem[]>([]), preview = ref<MigrationPreview | null>(null);
  const choices = ref<Record<string, Choice>>({});
  const message = (e: unknown) => e instanceof Error ? e.message : String(e);
  async function showPreview(id: string) {
    if (busy.value) return;
    const current = options.begin(), who = owner.value;
    busy.value = true; error.value = "";
    try {
      const value = await makeApi(who).preview(id);
      if (!current()) return;
      preview.value = value;
      choices.value = Object.fromEntries(value.chapters.map(c => [c.chapter_id, { plan_source: "editor", adopt_current: false }]));
    } catch (e) { if (current()) error.value = message(e); }
    finally { if (current()) busy.value = false; }
  }
  async function migrate() {
    const value = preview.value;
    if (!value || busy.value || !options.canLeave()) return;
    const who = owner.value;
    const saved = await options.importProject(value.project_id, { fingerprint: value.source_fingerprint,
      choices: Object.entries(choices.value).map(([chapter_id, choice]) => ({ chapter_id, ...choice })) });
    if (!saved || who !== owner.value || preview.value !== value) return;
    preview.value = null; choices.value = {};
    const current = options.capture();
    try { const list = await makeApi(who).legacy(); if (current()) legacyProjects.value = list; }
    catch (e) { if (current()) notice.value += ` 旧作品列表暂未刷新：${message(e)}`; }
  }
  function resetMigration() { legacyProjects.value = []; preview.value = null; choices.value = {}; }
  return { legacyProjects, preview, choices, showPreview, migrate, resetMigration };
}
