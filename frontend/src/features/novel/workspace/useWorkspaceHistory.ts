import { ref, type Ref } from "vue";
import { workspaceApi } from "./api";
import type { Workspace, Chapter, History } from "./types";

// History is read-only until the coordinator explicitly restores a version.
export function useWorkspaceHistory(owner: Ref<string>, project: Ref<Workspace | null>, chapter: Ref<Chapter | null>,
  capture: () => () => boolean, makeApi = workspaceApi) {
  const history = ref<History>({ plans: [], versions: [], acceptances: [] });
  function clearHistory() { history.value = { plans: [], versions: [], acceptances: [] }; }
  async function loadHistory() {
    if (!project.value || !chapter.value) return;
    const p = project.value.id, c = chapter.value.id, who = owner.value, current = capture();
    const result = await makeApi(who).history(p, c);
    if (current() && project.value?.id === p && chapter.value?.id === c) history.value = result;
  }
  return { history, clearHistory, loadHistory };
}
