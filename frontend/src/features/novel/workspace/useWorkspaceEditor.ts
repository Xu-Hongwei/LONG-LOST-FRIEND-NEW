import { computed, ref, watch, type Ref } from "vue";
import { workspaceDraftKey, workspaceDrafts } from "./drafts";
import { clone, draftBase, editorSeed, emptyPlan, type Workspace, type EditorDraft } from "./types";

export type Preserve = "plan" | "text" | "chapter";

// Owns server baselines and browser drafts. It never performs server writes.
export function useWorkspaceEditor(owner: Ref<string>, onInstall: () => void) {
  const project = ref<Workspace | null>(null), chapterId = ref("");
  const chapter = computed(() => project.value?.chapters.find(c => c.id === chapterId.value) || null);
  const draft = ref<EditorDraft>({ title: "", body: "", plan: emptyPlan() });
  const settings = ref({ protagonist: "", worldview: "", outline: "", style: "", target_length: 1800 });
  const projectTitle = ref("");
  const draftWarning = ref("");
  const pendingDraft = ref<{ draft: EditorDraft; label: string } | null>(null);
  const cache = workspaceDrafts();
  let hydrating = false, key = "", base = "";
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
    pendingDraft.value = null; onInstall(); key = "";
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

  function chooseDraft(local: boolean) {
    if (!pendingDraft.value) return;
    try {
      cache.backup(key); cache.acknowledge(key);
      const chosen = local ? pendingDraft.value.draft : seed.value!;
      hydrating = true; draft.value = clone(chosen); hydrating = false;
      pendingDraft.value = null; flush();
    } catch (e) { draftWarning.value = message(e); }
  }
  function reset() {
    hydrating = true; key = ""; base = "";
    project.value = null; chapterId.value = ""; pendingDraft.value = null; draftWarning.value = "";
    projectTitle.value = "";
    settings.value = { protagonist: "", worldview: "", outline: "", style: "", target_length: 1800 };
    draft.value = { title: "", body: "", plan: emptyPlan() };
    hydrating = false; onInstall();
  }
  function resetToSeed() {
    hydrating = true;
    if (project.value && chapter.value) draft.value = editorSeed(project.value, chapter.value);
    hydrating = false;
  }
  const legacyRaw = () => project.value && chapter.value ? cache.legacyRaw(project.value, chapter.value) : null;
  return { project, chapterId, chapter, draft, settings, projectTitle, draftWarning, pendingDraft,
    planDirty, textDirty, dirty, settingsDirty, install, reset, resetToSeed, flush, chooseDraft, legacyRaw };
}
