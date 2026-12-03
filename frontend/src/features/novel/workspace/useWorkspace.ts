import { onScopeDispose, ref, watch, type Ref } from "vue";
import { workspaceApi } from "./api";
import { useWorkspaceActivity } from "./useWorkspaceActivity";
import { useWorkspaceEditor, type Preserve } from "./useWorkspaceEditor";
import { useWorkspaceHistory } from "./useWorkspaceHistory";
import { useWorkspaceFacts } from "./useWorkspaceFacts";
import { useWorkspaceMigration } from "./useWorkspaceMigration";
import { clone, type Workspace, type ProjectListItem } from "./types";
import type { ChapterAction, ChapterActionPayloads } from './commands';
type SaveArea = "settings" | "plan" | "text";

export function useWorkspace(owner: Ref<string>, makeApi = workspaceApi) {
  const projects = ref<ProjectListItem[]>([]);
  const newTitle = ref(""), chapterTitle = ref("");
  const busy = ref(false), error = ref(""), notice = ref("");
  const operationArea = ref<SaveArea | null>(null);
  let token = 0;
  const capture = () => { const view = token, who = owner.value; return () => view === token && who === owner.value; };
  const begin = () => { token++; return capture(); };
  const message = (e: unknown) => e instanceof Error ? e.message : String(e);
  const editor = useWorkspaceEditor(owner, () => clearHistory());
  const { project, chapterId, chapter, draft, settings, projectTitle, draftWarning, pendingDraft,
    dirty, planDirty, textDirty, settingsDirty, install, flush, chooseDraft } = editor;
  const { history, clearHistory, loadHistory } = useWorkspaceHistory(owner, project, chapter, capture, makeApi);

  function canLeave() {
    if (factDraft.value) { error.value = "请先保存事实修正，或取消事实编辑。"; return false; }
    if (pendingDraft.value) { error.value = "请先处理草稿差异再切换，或导出当前输入备份。"; return false; }
    if (settingsDirty.value) { error.value = "请先保存作品资料，或撤销资料修改后再切换。"; return false; }
    return flush();
  }

  async function open(id: string) {
    if (busy.value || !canLeave()) return;
    const view = ++token, who = owner.value;
    busy.value = true; error.value = ""; notice.value = ""; operationArea.value = null;
    try {
      const value = await makeApi(who).get(id);
      if (view !== token || owner.value !== who) return;
      install(value); await loadHistory();
    } catch (e) { if (view === token) error.value = message(e); }
    finally { if (view === token) busy.value = false; }
  }

  async function selectChapter(id: string) {
    if (busy.value || !project.value || !canLeave()) return;
    const view = ++token; notice.value = ""; error.value = ""; operationArea.value = null; install(project.value, id);
    try { await loadHistory(); } catch (e) { if (view === token) error.value = message(e); }
  }

  async function run(operation: () => Promise<Workspace>, success: string, preserve?: Preserve, selectLast = false, area: SaveArea | null = null, keepSettings = false) {
    if (busy.value || pendingDraft.value) return false;
    const view = ++token, who = owner.value;
    busy.value = true; error.value = ""; notice.value = ""; operationArea.value = area;
    try {
      const result = await operation();
      if (view !== token || owner.value !== who) return false;
      // An acknowledged write supplies the new baseline, never an old local draft.
      install(result, selectLast ? result.chapters.at(-1)?.id : chapterId.value, preserve || "plan", keepSettings);
      if (!preserve || selectLast) editor.resetToSeed();
      flush(); notice.value = success;
      // The write has succeeded. A later refresh failure must not look like a failed save.
      try {
        const list = await makeApi(who).list();
        if (view === token && owner.value === who) { projects.value = list; await loadHistory(); }
      } catch (e) { if (view === token) notice.value = `${success} 列表或历史暂未刷新：${message(e)}`; }
      return view === token && owner.value === who;
    } catch (e) { if (view === token) error.value = message(e); return false; }
    finally { if (view === token) busy.value = false; }
  }

  function act<A extends ChapterAction>(action: A, payload: ChapterActionPayloads[A], success: string, preserve?: "plan" | "text") {
    const p = project.value, c = chapter.value;
    if (!p || !c || busy.value) return;
    operationArea.value = ["plans", "plan-selection"].includes(action) ? "plan" : ["versions", "acceptance", "restore"].includes(action) ? "text" : null;
    notice.value = "";
    if (factDraft.value && action !== "facts-correction") { error.value = "请先保存或取消事实编辑。"; return; }
    const draftSave = action === "plans" || action === "versions";
    if (settingsDirty.value && !draftSave) { error.value = "请先保存或撤销作品资料修改。"; return; }
    return run(() => makeApi(owner.value).act(p.id, c.id, action, { expected_revision: p.revision, ...payload }), success, preserve, false, operationArea.value, draftSave && settingsDirty.value);
  }
  const savePlan = () => act("plans", { content: clone(draft.value.plan) }, "章节计划已保存为候选。", "text");
  const selectPlan = () => chapter.value?.candidate_plan_id && act("plan-selection", { plan_id: chapter.value.candidate_plan_id }, "已采用这份章节计划。", "text");
  const saveText = () => act("versions", { title: draft.value.title, body: draft.value.body }, "正文草稿已保存，正式版本未改变。", "plan");
  function adopt() {
    const p = project.value, c = chapter.value, versionId = c?.working_version_id;
    if (dirty.value || !p || !c || !versionId) return;
    const requestKey = `adopt:${versionId}:${c.selected_plan_id || "manual"}:${p.revision}`;
    return act("acceptance", { version_id: versionId, plan_id: c.selected_plan_id, request_key: requestKey.slice(0, 120) }, "正文已采用，已建立事实整理任务；结果请查看下方故事事实。");
  }
  const restore = (id: string, plan: boolean) => !dirty.value && act("restore", { version_id: id, restore_plan: plan }, "历史正文已恢复为新草稿，正式正文未改变。");
  async function create() {
    if (!canLeave()) return;
    if (await run(() => makeApi(owner.value).create(newTitle.value), "作品已创建。", undefined, true)) newTitle.value = "";
  }
  async function addChapter() {
    if (!project.value || !canLeave()) return;
    const p = project.value;
    if (await run(() => makeApi(owner.value).addChapter(p.id, { title: chapterTitle.value, expected_revision: p.revision }), "章节已创建。", undefined, true)) chapterTitle.value = "";
  }
  function saveSettings() {
    const p = project.value; if (!p || busy.value) return;
    operationArea.value = "settings"; notice.value = "";
    if (factDraft.value) { error.value = "请先保存或取消事实编辑。"; return; }
    // A settings write changes the server baseline, not the author's chapter input.
    return run(() => makeApi(owner.value).update(p.id, { title: projectTitle.value, settings: clone(settings.value), expected_revision: p.revision }), "作品资料已保存；章节输入已保留，已有计划可能需要核对后重新保存。", "chapter", false, "settings");
  }
  const discardSettings = () => { if (project.value) { projectTitle.value = project.value.title; settings.value = clone(project.value.settings); } };
  const { legacyProjects, preview, choices, showPreview, migrate, resetMigration } = useWorkspaceMigration({
    owner, busy, error, notice, begin, capture, canLeave,
    importProject: (id, payload) => run(() => makeApi(owner.value).migrate(id, payload), "旧作品已迁移，原始资料与历史快照已完整归档。", undefined, true),
  }, makeApi);
  function download(filename: string, content: string, mime = "text/markdown;charset=utf-8") {
    const url = URL.createObjectURL(new Blob([content], { type: mime }));
    const a = document.createElement("a"); a.href = url; a.download = filename; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  function exportBook(accepted: boolean) {
    if (!project.value) return;
    const text = project.value.chapters.map(c => { const v = accepted ? c.accepted_version : c.working_version;
      return `## ${c.chapter_order}. ${v?.title || c.title}\n\n${c.dependency_status === "stale" ? "[前文依据待复核]\n\n" : ""}${v?.body || "[本章尚无所选范围的正文]"}`; }).join("\n\n");
    download(`${project.value.title}-${accepted ? "采用版" : "已保存草稿"}.md`, `# ${project.value.title}\n\n${text}`);
  }
  const exportInput = () => download("当前未保存输入.json", JSON.stringify(draft.value, null, 2), "application/json");
  function exportLegacyLocal() {
    if (!project.value || !chapter.value) return;
    try { const raw = editor.legacyRaw(); if (raw === null) { notice.value = "这台浏览器没有该章的旧本机草稿。"; return; } download("迁移前本机草稿原件.json", raw, "application/json"); }
    catch (e) { error.value = message(e); }
  }
  async function exportArchive() { if (!project.value) return; try { download("旧作品完整归档.json", JSON.stringify(await makeApi(owner.value).archive(project.value.id), null, 2), "application/json"); } catch (e) { error.value = message(e); } }

  const unload = (event: BeforeUnloadEvent) => { if (!flush() || dirty.value || settingsDirty.value || factDraft.value) { event.preventDefault(); event.returnValue = ""; } };
  const model = useWorkspaceActivity(owner, project, chapter, () => {
    if (busy.value || pendingDraft.value || dirty.value || settingsDirty.value || factDraft.value) { error.value = "请先保存当前修改、处理草稿差异，再执行模型操作。"; return true; }
    return false;
  }, makeApi);
  const { factDraft, editFacts, addFact, saveFacts, updateFactEvidence, addFactEvidence, removeFactEvidence, exportFacts, resetFacts } = useWorkspaceFacts({
    chapter, currentFacts: model.currentFacts, error, download,
    blocked: () => busy.value || dirty.value || settingsDirty.value || !!pendingDraft.value,
    save: payload => act("facts-correction", payload, "事实已确认；后续章节的依据需要重新核对。"),
    refresh: model.refreshActivity,
  });
  function loadModelResult() {
    if (!project.value || dirty.value || settingsDirty.value || pendingDraft.value || factDraft.value) { error.value = "请先保存当前输入，再载入模型结果；也可从历史版本查看。"; return; }
    const id = project.value.id;
    return run(() => makeApi(owner.value).get(id), "已载入最新保存结果。新正文需要单独检查和采用。");
  }
  watch(owner, async who => {
    const view = ++token;
    resetFacts(); editor.reset(); resetMigration();
    projects.value = []; error.value = ""; notice.value = ""; operationArea.value = null; busy.value = false;
    newTitle.value = ""; chapterTitle.value = "";
    if (!who) return;
    busy.value = true;
    try {
      const [list, legacy] = await Promise.all([makeApi(who).list(), makeApi(who).legacy()]);
      if (view !== token) return;
      projects.value = list; legacyProjects.value = legacy;
      let last = ""; try { last = window.localStorage.getItem(`campus.workspace-last:${who}`) || ""; } catch { /* Selection is optional. */ }
      const selected = list.find(p => p.id === last) || list[0];
      if (selected) { const value = await makeApi(who).get(selected.id); if (view !== token) return; install(value); await loadHistory(); }
    } catch (e) { if (view === token) error.value = message(e); }
    finally { if (view === token) busy.value = false; }
  }, { immediate: true, flush: "sync" });
  window.addEventListener("beforeunload", unload);
  onScopeDispose(() => { flush(); token++; window.removeEventListener("beforeunload", unload); });
  return { projects, legacyProjects, project, chapterId, chapter, draft, settings, projectTitle, newTitle, chapterTitle,
    busy, error, notice, operationArea, draftWarning, pendingDraft, preview, choices, history, dirty, planDirty, textDirty, settingsDirty,
    open, selectChapter, create, addChapter, savePlan, selectPlan, saveText, adopt, restore, chooseDraft, saveSettings, discardSettings,
    showPreview, migrate, exportBook, exportInput, exportArchive, exportLegacyLocal, canLeave, model, loadModelResult, factDraft, editFacts, addFact, saveFacts,
    updateFactEvidence, addFactEvidence, removeFactEvidence, exportFacts };
}
