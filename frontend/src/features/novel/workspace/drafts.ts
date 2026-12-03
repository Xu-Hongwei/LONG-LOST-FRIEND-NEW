import type { CachedDraft, EditorDraft, Workspace, Chapter } from "./types";
import { clone, editorSeed } from "./types";

export const workspaceDraftKey = (owner: string, project: string, chapter: string) =>
  "campus.workspace-draft.v2:" + [owner, project, chapter].map(encodeURIComponent).join(":");

function legacyKey(project: Workspace, chapter: Chapter) {
  if (!project.origin) return "";
  const oldChapter = Object.keys(project.origin.chapter_map).find(id => project.origin!.chapter_map[id] === chapter.id);
  return oldChapter ? "campus.chapter-draft.v1:" + [project.owner_id, project.origin.session_id, project.origin.project_id, oldChapter].map(encodeURIComponent).join(":") : "";
}

function validDraft(raw: unknown): raw is CachedDraft {
  const value = raw as CachedDraft;
  const p = value?.draft?.plan;
  return value?.version === 2 && typeof value.base === "string" && typeof value.draft?.title === "string" && typeof value.draft?.body === "string"
    && !!p && typeof p.goal === "string" && typeof p.end_state === "string" && typeof p.writing?.target_length === "number"
    && (p.completion_mode === undefined || ["legacy", "conditions"].includes(p.completion_mode))
    && typeof p.writing.style === "string" && typeof p.writing.pov === "string"
    && [p.boundaries, p.sequence, p.material_refs].every(a => Array.isArray(a) && a.every(v => typeof v === "string"))
    && Array.isArray(p.requirements) && p.requirements.every(v => typeof v.id === "string" && typeof v.text === "string")
    && Array.isArray(p.scenes) && p.scenes.every(s => s && [s.id, s.location, s.pov, s.purpose, s.end_state].every(v => typeof v === "string") && Array.isArray(s.participants) && s.participants.every(v => typeof v === "string"));
}

export function workspaceDrafts(getStorage: () => Storage = () => window.localStorage) {
  const observed = new Map<string, string | null>();
  return {
    legacyRaw(project: Workspace, chapter: Chapter) { const key = legacyKey(project, chapter); return key ? getStorage().getItem(key) : null; },
    backup(key: string) {
      const store = getStorage(); const raw = store.getItem(key);
      if (raw !== null) store.setItem(`${key}:backup:${Date.now()}`, raw);
    },
    acknowledge(key: string) { observed.set(key, getStorage().getItem(key)); },
    load(key: string): CachedDraft | null {
      const raw = getStorage().getItem(key);
      if (observed.has(key) && observed.get(key) !== raw) throw new Error("另一页面已更新本机草稿，请比较后选择；当前输入不会覆盖它。");
      observed.set(key, raw);
      if (raw === null) return null;
      let value: unknown;
      try { value = JSON.parse(raw); } catch { throw new Error("本机草稿无法读取，原记录已保留。"); }
      if (!validDraft(value)) throw new Error("本机草稿格式不完整，原记录已保留。");
      return value;
    },
    save(key: string, value: CachedDraft) {
      const store = getStorage();
      if (!observed.has(key) || observed.get(key) !== store.getItem(key)) throw new Error("另一页面已更新本机草稿。当前输入已保留，请先复制或导出后再重新载入。");
      const raw = JSON.stringify(value);
      try { store.setItem(key, raw); } catch { throw new Error("本机暂存失败，请保存到作品或导出当前输入后再离开。"); }
      observed.set(key, raw);
    },
    legacy(project: Workspace, chapter: Chapter): EditorDraft | null {
      const key = legacyKey(project, chapter);
      if (!key) return null;
      const raw = getStorage().getItem(key);
      if (!raw) return null;
      let value;
      try { value = JSON.parse(raw); } catch { throw new Error("旧本机草稿无法读取，原记录已保留。"); }
      if (value.version !== 1 || !value.draft || ![value.draft.title, value.draft.body, value.draft.goal].every(v => typeof v === "string")) throw new Error("旧本机草稿不完整，原记录已保留。");
      const result = clone(editorSeed(project, chapter));
      result.plan.completion_mode = "legacy";
      result.title = value.draft.title; result.body = value.draft.body; result.plan.goal = value.draft.goal;
      const card = value.draft.scene_card || {};
      if (typeof card.ending_beat === "string") result.plan.end_state = card.ending_beat;
      const strings = (v: unknown): string[] => Array.isArray(v) ? v.filter(s => typeof s === "string") : typeof v === "string" && v ? [v] : [];
      if (card.forbidden_progress !== undefined) result.plan.boundaries = strings(card.forbidden_progress);
      if (card.surface_event !== undefined) result.plan.sequence = strings(card.surface_event);
      if (Object.keys(card).length) {
        const scene = result.plan.scenes[0] || { id: "legacy_draft_scene", location: "", pov: "", participants: [], purpose: "", end_state: "" };
        for (const [from, to] of [["current_scene", "location"], ["pov", "pov"], ["character_desire", "purpose"], ["ending_beat", "end_state"]] as const) if (typeof card[from] === "string") scene[to] = card[from];
        if (card.present_characters !== undefined) scene.participants = strings(card.present_characters);
        result.plan.scenes[0] = scene;
      }
      return result; // Never delete the original v1 record.
    },
  };
}
