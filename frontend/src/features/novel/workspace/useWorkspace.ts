import { computed, onScopeDispose, ref, watch, type Ref } from "vue";
import { workspaceApi } from "./api";
import { workspaceDraftKey, workspaceDrafts } from "./drafts";
import { useWorkspaceActivity } from "./useWorkspaceActivity";
import { evidenceSpans, factReady, editEvidence, factExport } from "./facts";
type SaveArea = "settings" | "plan" | "text";
type Preserve = "plan" | "text" | "chapter";
import { clone, draftBase, editorSeed, emptyPlan, type Workspace, type EditorDraft, type ProjectListItem, type History, type MigrationPreview, type Fact } from "./types";

export function useWorkspace(owner: Ref<string>, makeApi = workspaceApi) {
  const projects = ref<ProjectListItem[]>([]), legacyProjects = ref<ProjectListItem[]>([]);
  const project = ref<Workspace | null>(null), chapterId = ref("");
  const chapter = computed(() => project.value?.chapters.find(c => c.id === chapterId.value) || null);
  const draft = ref<EditorDraft>({ title: "", body: "", plan: emptyPlan() });
  const settings = ref({ protagonist: "", worldview: "", outline: "", style: "", target_length: 1800 });
  const projectTitle = ref(""), newTitle = ref(""), chapterTitle = ref("");
  const history = ref<History>({ plans: [], versions: [] });
  const busy = ref(false), error = ref(""), notice = ref(""), draftWarning = ref("");
  const operationArea = ref<SaveArea | null>(null);
  const pendingDraft = ref<{ draft: EditorDraft; label: string } | null>(null);
  const preview = ref<MigrationPreview | null>(null);
  const factDraft = ref<Fact[] | null>(null);
  let factEditBase: { acceptance_id: string; expected_fact_id: string | null } | null = null;
  const choices = ref<Record<string, { plan_source: string; adopt_current: boolean }>>({});
  const cache = workspaceDrafts();
  let token = 0, hydrating = false, key = "", base = "";
  const seed = computed(() => project.value && chapter.value ? editorSeed(project.value, chapter.value) : null);
  const planDirty = computed(() => !!seed.value && JSON.stringify(seed.value.plan) !== JSON.stringify(draft.value.plan));
  const textDirty = computed(() => !!seed.value && (draft.value.body !== seed.value.body || draft.value.title !== seed.value.title));
  const dirty = computed(() => planDirty.value || textDirty.value);
  const settingsDirty = computed(() => !!project.value && (projectTitle.value !== project.value.title || JSON.stringify(settings.value) !== JSON.stringify(project.value.settings)));
  const message = (e: unknown) => e instanceof Error ? e.message : String(e);

  function flush() {
    if (!key || hydrating || pendingDraft.value) return true;
    try { cache.save(key, { version: 2, base, draft: clone(draft.value) }); draftWarning.value = ""; return true; }
    catch (e) { draftWarning.value = message(e); return false; }
  }
  watch(draft, flush, { deep: true, flush: "sync" });

  function install(value: Workspace, selected = chapterId.value, preserve?: Preserve, keepSettings = false) {
    const previous = clone(draft.value);
    const previousSettings = clone(settings.value), previousTitle = projectTitle.value;
    hydrating = true;
    draftWarning.value = "";
    project.value = value; projectTitle.value = value.title; settings.value = clone(value.settings);
    if (keepSettings) { settings.value = previousSettings; projectTitle.value = previousTitle; }
    let remembered = ""; try { remembered = window.localStorage.getItem(`campus.workspace-chapter:${owner.value}:${value.id}`) || ""; } catch { /* Optional navigation memory. */ }
    chapterId.value = value.chapters.some(c => c.id === selected) ? selected : value.chapters.some(c => c.id === remembered) ? remembered : value.chapters[0]?.id || "";
    pendingDraft.value = null; history.value = { plans: [], versions: [] }; key = "";
    if (chapter.value) {
      draft.value = editorSeed(value, chapter.value);
      key = workspaceDraftKey(owner.value, value.id, chapterId.value); base = draftBase(value, chapter.value);
      if (preserve === "plan" || preserve === "chapter") draft.value.plan = previous.plan;
      if (preserve === "text" || preserve === "chapter") { draft.value.body = previous.body; draft.value.title = previous.title; }
      try {
        const saved = cache.load(key);
        if (preserve) {
          // The acknowledged write updates only its own fields; other input stays.
        } else if (saved) {
          if (saved.base === base) draft.value = clone(saved.draft);
          else if (JSON.stringify(saved.draft) !== JSON.stringify(draft.value)) pendingDraft.value = { draft: saved.draft, label: "本机草稿与项目保存内容不同，请比较后选择。" };
        } else {
          const legacy = cache.legacy(value, chapter.value);
          if (legacy) pendingDraft.value = { draft: legacy, label: "找到迁移前的本机草稿。载入后只作为草稿，原记录仍保留。" };
        }
      } catch (e) { draftWarning.value = message(e); pendingDraft.value = { draft: clone(draft.value), label: "本机记录已变化或无法读取。当前输入已保留，选择后原记录会备份。" }; }
    }
    hydrating = false;
    try { window.localStorage.setItem(`campus.workspace-last:${owner.value}`, value.id); window.localStorage.setItem(`campus.workspace-chapter:${owner.value}:${value.id}`, chapterId.value); } catch { /* Editor draft separately reports storage errors. */ }
  }

  async function loadHistory(view = token) {
    if (!project.value || !chapter.value) return;
    const p = project.value.id, c = chapter.value.id, who = owner.value;
    const result = await makeApi(who).history(p, c);
    if (view === token && project.value?.id === p && chapterId.value === c && owner.value === who) history.value = result;
  }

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
      install(value); await loadHistory(view);
    } catch (e) { if (view === token) error.value = message(e); }
    finally { if (view === token) busy.value = false; }
  }

  async function selectChapter(id: string) {
    if (busy.value || !project.value || !canLeave()) return;
    const view = ++token; notice.value = ""; error.value = ""; operationArea.value = null; install(project.value, id);
    try { await loadHistory(view); } catch (e) { if (view === token) error.value = message(e); }
  }

  async function run(operation: () => Promise<Workspace>, success: string, preserve?: Preserve, selectLast = false, area: SaveArea | null = null, keepSettings = false) {
    if (busy.value || pendingDraft.value) return;
    const view = ++token, who = owner.value;
    busy.value = true; error.value = ""; notice.value = ""; operationArea.value = area;
    try {
      const result = await operation();
      if (view !== token || owner.value !== who) return;
      // An acknowledged write supplies the new baseline, never an old local draft.
      install(result, selectLast ? result.chapters.at(-1)?.id : chapterId.value, preserve || "plan", keepSettings);
      if (!preserve || selectLast) { hydrating = true; if (chapter.value) draft.value = editorSeed(result, chapter.value); hydrating = false; }
      flush(); notice.value = success;
      // The write has succeeded. A later refresh failure must not look like a failed save.
      try {
        const list = await makeApi(who).list();
        if (view === token && owner.value === who) { projects.value = list; await loadHistory(view); }
      } catch (e) { if (view === token) notice.value = `${success} 列表或历史暂未刷新：${message(e)}`; }
    } catch (e) { if (view === token) error.value = message(e); }
    finally { if (view === token) busy.value = false; }
  }

  function act(action: string, payload: object, success: string, preserve?: "plan" | "text") {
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
    if (dirty.value || !chapter.value?.working_version_id) return;
    const p = project.value!, c = chapter.value;
    const requestKey = `adopt:${c.working_version_id}:${c.selected_plan_id || "manual"}:${p.revision}`;
    return act("acceptance", { version_id: c.working_version_id, plan_id: c.selected_plan_id, request_key: requestKey.slice(0, 120) }, "正文已采用，已建立事实整理任务；结果请查看下方故事事实。");
  }
  const restore = (id: string, plan: boolean) => !dirty.value && act("restore", { version_id: id, restore_plan: plan }, "历史正文已恢复为新草稿，正式正文未改变。");
  function chooseDraft(local: boolean) {
    if (!pendingDraft.value) return;
    try {
      cache.backup(key); cache.acknowledge(key);
      const chosen = local ? pendingDraft.value.draft : seed.value!;
      hydrating = true; draft.value = clone(chosen); hydrating = false;
      pendingDraft.value = null; flush();
    } catch (e) { draftWarning.value = message(e); }
  }
  async function create() {
    if (!canLeave()) return;
    await run(() => makeApi(owner.value).create(newTitle.value), "作品已创建。", undefined, true);
    if (!error.value) newTitle.value = "";
  }
  async function addChapter() {
    if (!project.value || !canLeave()) return;
    const p = project.value;
    await run(() => makeApi(owner.value).addChapter(p.id, { title: chapterTitle.value, expected_revision: p.revision }), "章节已创建。", undefined, true);
    if (!error.value) chapterTitle.value = "";
  }
  function saveSettings() {
    const p = project.value; if (!p || busy.value) return;
    operationArea.value = "settings"; notice.value = "";
    if (factDraft.value) { error.value = "请先保存或取消事实编辑。"; return; }
    // A settings write changes the server baseline, not the author's chapter input.
    return run(() => makeApi(owner.value).update(p.id, { title: projectTitle.value, settings: clone(settings.value), expected_revision: p.revision }), "作品资料已保存；章节输入已保留，已有计划可能需要核对后重新保存。", "chapter", false, "settings");
  }
  const discardSettings = () => { if (project.value) { projectTitle.value = project.value.title; settings.value = clone(project.value.settings); } };
  async function showPreview(id: string) {
    if (busy.value) return;
    const view = ++token; busy.value = true; error.value = "";
    try { const value = await makeApi(owner.value).preview(id); if (view !== token) return; preview.value = value;
      choices.value = Object.fromEntries(value.chapters.map(c => [c.chapter_id, { plan_source: "editor", adopt_current: false }]));
    } catch (e) { if (view === token) error.value = message(e); }
    finally { if (view === token) busy.value = false; }
  }
  async function migrate() {
    const value = preview.value; if (!value || !canLeave()) return;
    await run(() => makeApi(owner.value).migrate(value.project_id, { fingerprint: value.source_fingerprint,
      choices: Object.entries(choices.value).map(([chapter_id, choice]) => ({ chapter_id, ...choice })) }), "旧作品已迁移，原始资料与历史快照已完整归档。", undefined, true);
    if (!error.value) { preview.value = null; const view = token, who = owner.value; const list = await makeApi(who).legacy(); if (view === token && who === owner.value) legacyProjects.value = list; }
  }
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
    try { const raw = cache.legacyRaw(project.value, chapter.value); if (raw === null) { notice.value = "这台浏览器没有该章的旧本机草稿。"; return; } download("迁移前本机草稿原件.json", raw, "application/json"); }
    catch (e) { error.value = message(e); }
  }
  async function exportArchive() { if (!project.value) return; try { download("旧作品完整归档.json", JSON.stringify(await makeApi(owner.value).archive(project.value.id), null, 2), "application/json"); } catch (e) { error.value = message(e); } }

  watch(owner, async who => {
    factDraft.value = null;
    const view = ++token; hydrating = true; key = ""; project.value = null; chapterId.value = ""; pendingDraft.value = null;
    projects.value = []; legacyProjects.value = []; preview.value = null; error.value = ""; notice.value = ""; operationArea.value = null; hydrating = false;
    if (!who) return;
    busy.value = true;
    try {
      const [list, legacy] = await Promise.all([makeApi(who).list(), makeApi(who).legacy()]);
      if (view !== token) return;
      projects.value = list; legacyProjects.value = legacy;
      let last = ""; try { last = window.localStorage.getItem(`campus.workspace-last:${who}`) || ""; } catch { /* Selection is optional. */ }
      const selected = list.find(p => p.id === last) || list[0];
      if (selected) { const value = await makeApi(who).get(selected.id); if (view !== token) return; install(value); await loadHistory(view); }
    } catch (e) { if (view === token) error.value = message(e); }
    finally { if (view === token) busy.value = false; }
  }, { immediate: true });
  const unload = (event: BeforeUnloadEvent) => { if (!flush() || dirty.value || settingsDirty.value || factDraft.value) { event.preventDefault(); event.returnValue = ""; } };
  const model = useWorkspaceActivity(owner, project, chapter, () => {
    if (busy.value || pendingDraft.value || dirty.value || settingsDirty.value || factDraft.value) { error.value = "请先保存当前修改、处理草稿差异，再执行模型操作。"; return true; }
    return false;
  }, makeApi);
  function editFacts() {
    if (!chapter.value?.acceptance_id || chapter.value.dependency_status === 'stale' || busy.value || dirty.value || settingsDirty.value || pendingDraft.value) return;
    factEditBase = { acceptance_id: chapter.value.acceptance_id, expected_fact_id: model.currentFacts.value?.id || null };
    factDraft.value = clone(model.currentFacts.value?.content.facts || []);
  }
  function exportFacts() {
    if (!chapter.value || !model.currentFacts.value) return;
    try { download('章节事实与证据.json', JSON.stringify(factExport(chapter.value, model.currentFacts.value), null, 2), 'application/json'); }
    catch (e) { error.value = message(e); }
  }
  function addFact() {
    if (factDraft.value && factDraft.value.length < 100) factDraft.value.push({ category: 'event', subject: '', statement: '', evidence: '' });
  }
  function updateFactEvidence(index: number, span: number, text: string) {
    const fact = factDraft.value?.[index];
    if (fact) editEvidence(fact, span, text);
  }
  function addFactEvidence(index: number) {
    const fact = factDraft.value?.[index];
    if (fact && evidenceSpans(fact).length < 3) fact.evidence = [...evidenceSpans(fact), { text: '' }];
  }
  function removeFactEvidence(index: number, span: number) {
    const fact = factDraft.value?.[index];
    if (fact && evidenceSpans(fact).length > 1) fact.evidence = evidenceSpans(fact).filter((_, i) => i !== span);
  }
  async function saveFacts() {
    if (!factDraft.value || !chapter.value || !factEditBase || dirty.value || settingsDirty.value) return;
    if (factDraft.value.some(f => !factReady(f))) {
      error.value = '请填写每条事实及对应的正文原文；人物认知或打算需注明人物。'; return;
    }
    await act("facts-correction", { ...factEditBase, content: { facts: clone(factDraft.value) } }, "事实已确认；后续章节的依据需要重新核对。");
    if (!error.value) { factDraft.value = null; await model.refreshActivity(); }
  }
  function loadModelResult() {
    if (!project.value || dirty.value || settingsDirty.value || pendingDraft.value || factDraft.value) { error.value = "请先保存当前输入，再载入模型结果；也可从历史版本查看。"; return; }
    const id = project.value.id;
    return run(() => makeApi(owner.value).get(id), "已载入最新保存结果。新正文需要单独检查和采用。");
  }
  window.addEventListener("beforeunload", unload);
  onScopeDispose(() => { flush(); token++; window.removeEventListener("beforeunload", unload); });
  return { projects, legacyProjects, project, chapterId, chapter, draft, settings, projectTitle, newTitle, chapterTitle,
    busy, error, notice, operationArea, draftWarning, pendingDraft, preview, choices, history, dirty, planDirty, textDirty, settingsDirty,
    open, selectChapter, create, addChapter, savePlan, selectPlan, saveText, adopt, restore, chooseDraft, saveSettings, discardSettings,
    showPreview, migrate, exportBook, exportInput, exportArchive, exportLegacyLocal, canLeave, model, loadModelResult, factDraft, editFacts, addFact, saveFacts,
    updateFactEvidence, addFactEvidence, removeFactEvidence, exportFacts };
}
