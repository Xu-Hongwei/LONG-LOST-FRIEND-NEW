import { computed, onScopeDispose, ref, watch, type Ref } from "vue";
import { workspaceApi } from "./api";
import type { Activity, Chapter, Workspace } from "./types";

// Polling changes diagnostics only. A late model result never installs editor content.
export function useWorkspaceActivity(owner: Ref<string>, project: Ref<Workspace | null>, chapter: Ref<Chapter | null>,
  blocked: () => boolean, makeApi = workspaceApi) {
  const activity = ref<Activity>({ tasks: [], reviews: [], facts: [], working_version_id: null });
  const taskError = ref(""), submitting = ref(false), instruction = ref("");
  let generation = 0, timer: ReturnType<typeof setTimeout> | undefined, disposed = false, reading = false;
  const active = computed(() => activity.value.tasks.some(t => ["queued", "running"].includes(t.status) && t.kind !== "extract_facts"));
  const reviewTask = computed(() => activity.value.tasks.find(t => t.kind === "review"));
  const currentReview = computed(() => reviewTask.value?.status === "succeeded" ? activity.value.reviews.find(r => !r.stale && r.version_id === chapter.value?.working_version_id && r.plan_id === chapter.value?.selected_plan_id) : undefined);
  const currentFacts = computed(() => activity.value.facts.find(f => !f.stale && f.acceptance_id === chapter.value?.acceptance_id));
  const hasNewText = computed(() => {
    const latest = activity.value.tasks.find(t => t.status === "succeeded" && t.result.version_id);
    return !!latest && latest.result.version_id === activity.value.working_version_id && latest.result.version_id !== chapter.value?.working_version_id;
  });
  const identity = () => [owner.value, project.value?.id || "", chapter.value?.id || ""].join("/");
  const message = (e: unknown) => e instanceof Error ? e.message : String(e);

  async function refreshActivity() {
    if (reading || disposed || !owner.value || !project.value || !chapter.value || !makeApi(owner.value).activity) return;
    const id = identity(), view = generation;
    reading = true;
    try {
      const result = await makeApi(owner.value).activity(project.value.id, chapter.value.id);
      if (view === generation && id === identity() && !disposed) { activity.value = result; taskError.value = ""; }
    } catch (e) { if (view === generation && !disposed) taskError.value = `任务状态暂未更新：${message(e)}`; }
    finally { reading = false; }
  }
  async function poll() {
    await refreshActivity();
    if (!disposed) timer = setTimeout(poll, 2000);
  }
  watch(identity, () => {
    generation++; activity.value = { tasks: [], reviews: [], facts: [], working_version_id: null }; taskError.value = ""; instruction.value = "";
    void refreshActivity();
  }, { immediate: true });
  timer = setTimeout(poll, 2000);

  async function startTask(kind: "generate" | "review" | "revise" | "facts") {
    const p = project.value, c = chapter.value;
    if (!p || !c || submitting.value || blocked()) return;
    if (kind !== "facts" && active.value) return;
    const review = currentReview.value;
    if (kind === "revise" && !review) { taskError.value = "请先检查当前已保存正文。"; return; }
    const id = identity(), view = generation;
    submitting.value = true; taskError.value = "";
    try {
      const api = makeApi(owner.value);
      if (kind === 'facts') {
        await api.task(p.id, c.id, 'fact-tasks', { expected_revision: p.revision });
      } else if (kind === 'revise' && review) {
        await api.task(p.id, c.id, 'model-tasks/revise', { expected_revision: p.revision,
          request_key: crypto.randomUUID(), instruction: instruction.value, review_id: review.id });
      } else if (kind === 'generate' || kind === 'review') {
        await api.task(p.id, c.id, `model-tasks/${kind}`, { expected_revision: p.revision,
          request_key: crypto.randomUUID(), instruction: '', review_id: null });
      }
      if (view === generation && id === identity()) await refreshActivity();
    } catch (e) { if (view === generation && id === identity()) taskError.value = message(e); }
    finally { submitting.value = false; }
  }
  async function cancelTask(id: string) {
    const view = generation;
    try { await makeApi(owner.value).cancel(id); if (view === generation) await refreshActivity(); }
    catch (e) { if (view === generation) taskError.value = message(e); }
  }
  onScopeDispose(() => { disposed = true; generation++; clearTimeout(timer); });
  return { activity, taskError, submitting, instruction, active, currentReview, currentFacts, reviewTask, hasNewText, startTask, cancelTask, refreshActivity };
}
