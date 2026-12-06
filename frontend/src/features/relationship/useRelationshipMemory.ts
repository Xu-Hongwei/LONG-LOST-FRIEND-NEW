import { computed, ref, watch, getCurrentScope, onScopeDispose, type Ref } from "vue";
import * as defaultApi from "./api";
import type { ContextSlot, MemoryItem, MemoryPane, MemoryPatch, MemoryHistoryEntry } from "../../types";

type MemoryFilter = "all" | "global" | "character" | "session" | "recall" | "history";

function readableError(err: unknown) {
  return err instanceof Error ? err.message : String(err);
}

export function useRelationshipMemory(
  sessionId: Ref<string>,
  memoryPane: Ref<MemoryPane | null>,
  promptSlots: Ref<ContextSlot[]>,
  busy: Ref<boolean>,
  error: Ref<string>,
  api = defaultApi
) {
  const manualNoteDraft = ref("");
  const memoryFilter = ref<MemoryFilter>("all");
  const editingMemoryId = ref("");
  const memoryDraft = ref<MemoryPatch>({});
  const expandedMemoryId = ref("");
  const expandedSlotKey = ref("");
  const memoryHistory = ref<MemoryHistoryEntry[]>([]);
  const memoryHistoryLoading = ref(false);
  const memoryHistoryError = ref('');
  let historyRequest = 0;
  const stateExpanded = ref(false);
  const bondExpanded = ref(false);
  const memorySaving = ref(false);
  let savedEdit = "";
  const editDrafts = new Map<string, { id: string; draft: MemoryPatch; saved: string }>();
  const editDirty = () => Boolean(editingMemoryId.value) && JSON.stringify(memoryDraft.value) !== savedEdit;
  function beforeUnload(event: BeforeUnloadEvent) {
    if (!editDirty() && !editDrafts.size && !memorySaving.value) return;
    event.preventDefault(); event.returnValue = "";
  }
  if (typeof window !== "undefined") {
    window.addEventListener("beforeunload", beforeUnload);
    if (getCurrentScope()) onScopeDispose(() => window.removeEventListener("beforeunload", beforeUnload));
  }
  let editRevision = 0;
  watch([editingMemoryId, memoryDraft], () => { editRevision++; }, { deep: true, flush: "sync" });

  let savedNote = memoryPane.value?.manual_note || "";
  const noteDrafts = new Map<string, string>();
  manualNoteDraft.value = savedNote;
  watch(sessionId, (session, previous) => {
    if (previous && manualNoteDraft.value !== savedNote) noteDrafts.set(previous, manualNoteDraft.value);
    savedNote = "";
    manualNoteDraft.value = noteDrafts.get(session) || "";
  }, { flush: "sync" });
  watch(memoryPane, (pane, previousPane) => {
    if (!pane) return;
    const clean = !noteDrafts.has(sessionId.value) && manualNoteDraft.value === savedNote;
    savedNote = pane.manual_note || "";
    if (clean) manualNoteDraft.value = savedNote;
    if (manualNoteDraft.value === savedNote) noteDrafts.delete(sessionId.value);
    const expanded = expandedMemoryId.value;
    if (expanded && pane.memories?.find(m => m.id === expanded)?.revision !== previousPane?.memories?.find(m => m.id === expanded)?.revision) {
      void loadMemoryHistory(expanded);
    }
  }, { flush: "sync" });

  const includedSlots = computed(() => promptSlots.value.filter((slot) => slot.included));
  const excludedSlots = computed(() => promptSlots.value.filter((slot) => !slot.included));
  const filteredMemories = computed(() => {
    if (!memoryPane.value) return [];
    if (memoryFilter.value === "recall") return memoryPane.value.last_recall || [];
    const active = (memory: MemoryItem) => !memory.status || memory.status === 'active';
    if (memoryFilter.value === 'history') return memoryPane.value.memories.filter(memory => !active(memory));
    const memories = memoryPane.value.memories.filter(active);
    if (memoryFilter.value === "all") return memories;
    return memories.filter((memory) => memory.memory_scope === memoryFilter.value);
  });
  const recallCount = computed(() => memoryPane.value?.last_recall?.length || 0);
  const memoryCounts = computed(() => {
    const all = memoryPane.value?.memories || [];
    const memories = all.filter(memory => !memory.status || memory.status === 'active');
    return {
      all: memories.length,
      global: memories.filter((memory) => memory.memory_scope === "global").length,
      character: memories.filter((memory) => memory.memory_scope === "character").length,
      session: memories.filter((memory) => memory.memory_scope === "session").length,
      recall: recallCount.value,
      history: all.length - memories.length
    };
  });
  const memoryDiagnostics = computed(() => memoryPane.value?.diagnostics || {});
  const postprocessStatus = computed(() => String(memoryDiagnostics.value.status || "idle"));
  const postprocessStatusLabel = computed(() => {
    const labels: Record<string, string> = {
      idle: "idle",
      queued: "queued",
      running: "running",
      succeeded: "succeeded",
      failed: "failed",
      skipped: "skipped",
      partial: "partial"
    };
    return labels[postprocessStatus.value] || postprocessStatus.value;
  });
  const postprocessStages = computed(() => {
    const stages = memoryDiagnostics.value.stages;
    if (!stages || typeof stages !== "object") return [];
    return ["memory", "state", "bond"].map((key) => {
      const stage = ((stages as Record<string, unknown>)[key] || {}) as Record<string, unknown>;
      return {
        key,
        status: String(stage.status || "idle"),
        detail: stage.error_type
          ? String(stage.error_type)
          : stage.reason
            ? String(stage.reason)
            : key === "bond" && stage.status === "succeeded"
              ? `${Number(stage.accepted_events_count || 0)}/${Number(stage.extracted_events_count || 0)} events${stage.policy_version === 2 ? ` / ${Number(stage.scored_events_count || 0)} scored` : ""}${stage.stage_changed ? " / stage changed" : ""}${stage.condition_changed ? " / condition changed" : ""}${stage.progression_frozen ? " / frozen" : ""}`
            : key === "memory" && stage.changed_count !== undefined
              ? `${Number(stage.changed_count ?? stage.stored_count ?? 0)} updated / ${Number(stage.rejected_count || 0)} skipped`
              : stage.updated !== undefined
                ? `updated ${stage.updated ? "yes" : "no"}`
                : stage.duration_ms !== undefined
                  ? `${Number(stage.duration_ms)}ms`
                  : ""
      };
    });
  });
  const postprocessDetail = computed(() => {
    const diagnostics = memoryDiagnostics.value;
    if (postprocessStatus.value === "failed") {
      return String(diagnostics.error_type || diagnostics.error_message || "unknown error");
    }
    if (postprocessStatus.value === "skipped") {
      return String(diagnostics.reason || "not available");
    }
    if (postprocessStatus.value === "succeeded") {
      return `${Number(diagnostics.changed_count ?? diagnostics.stored_count ?? 0)} updated / ${Number(diagnostics.extracted_count || 0)} extracted`;
    }
    if (postprocessStatus.value === "partial") {
      return `${Number(diagnostics.changed_count ?? diagnostics.stored_count ?? 0)} updated, some stages failed`;
    }
    if (postprocessStatus.value === "queued" || postprocessStatus.value === "running") {
      return String(diagnostics.user_message_id || "");
    }
    return "no recent analysis";
  });

  let sessionRevision = 0;
  watch(sessionId, (session, previous) => {
    if (previous && editDirty()) editDrafts.set(previous, { id: editingMemoryId.value, draft: { ...memoryDraft.value }, saved: savedEdit });
    sessionRevision++;
    memorySaving.value = false;
    const cached = editDrafts.get(session);
    editingMemoryId.value = cached?.id || "";
    memoryDraft.value = cached ? { ...cached.draft } : {};
    savedEdit = cached?.saved || "";
    editDrafts.delete(session);
    expandedMemoryId.value = "";
    historyRequest++;
    memoryHistory.value = [];
    memoryHistoryLoading.value = false;
    memoryHistoryError.value = '';
  }, { flush: "sync" });

  async function mutateMemory(action: (targetSession: string) => Promise<MemoryPane>, after?: () => void) {
    if (!sessionId.value || busy.value) return false;
    const target = sessionId.value;
    const revision = sessionRevision;
    const isCurrent = () => sessionId.value === target && sessionRevision === revision;
    busy.value = true;
    memorySaving.value = true;
    error.value = "";
    try {
      const pane = await action(target);
      if (!isCurrent()) return false;
      memoryPane.value = pane;
      after?.();
      return true;
    } catch (err) {
      if (isCurrent()) error.value = readableError(err);
      return false;
    } finally {
      if (isCurrent()) { busy.value = false; memorySaving.value = false; }
    }
  }

  async function saveMemoryNote() {
    if (!memoryPane.value) return false;
    const manual_note = manualNoteDraft.value;
    return mutateMemory((target) => api.patchMemory(target, { manual_note }));
  }

  async function applyProfileNote(line: string) {
    if (!sessionId.value || !memoryPane.value || busy.value) return false;
    if (!manualNoteDraft.value.split("\n").includes(line)) {
      manualNoteDraft.value = [manualNoteDraft.value, line].filter(Boolean).join("\n");
    }
    return saveMemoryNote();
  }

  async function toggleFreeze() {
    if (!memoryPane.value) return;
    const frozen = !memoryPane.value.frozen;
    await mutateMemory((target) => api.patchMemory(target, { frozen }));
  }

  function startEditMemory(memory: MemoryItem) {
    editingMemoryId.value = memory.id;
    memoryDraft.value = {
      memory_type: memory.memory_type,
      memory_scope: memory.memory_scope,
      content: memory.content,
      confidence: memory.confidence,
      importance: memory.importance,
      status: memory.status, expected_revision: memory.revision
    };
    savedEdit = JSON.stringify(memoryDraft.value);
  }

  function cancelEditMemory() {
    editingMemoryId.value = "";
    memoryDraft.value = {};
    savedEdit = "";
  }

  async function saveMemoryItem(memoryId: string) {
    if (editingMemoryId.value !== memoryId) return;
    const revision = editRevision;
    const payload = { ...memoryDraft.value };
    await mutateMemory((target) => api.updateMemoryItem(target, memoryId, payload), () => {
      if (editingMemoryId.value === memoryId && editRevision === revision) cancelEditMemory();
    });
  }

  async function removeMemoryItem(memoryId: string) {
    await mutateMemory((target) => api.deleteMemoryItem(target, memoryId), () => {
      if (editingMemoryId.value === memoryId) cancelEditMemory();
      if (expandedMemoryId.value === memoryId) expandedMemoryId.value = "";
    });
  }
  async function requestRemoveMemoryItem(memoryId: string, confirmDelete = (message: string) => window.confirm(message)) {
    if (!sessionId.value || busy.value) return;
    const item = memoryPane.value?.memories.find(memory => memory.id === memoryId);
    if (!item || !confirmDelete(`确定删除这条记忆？\n${item.content}\n删除后无法撤销。`)) return;
    await removeMemoryItem(memoryId);
  }

  async function toggleMemoryDetails(memoryId: string) {
    expandedMemoryId.value = expandedMemoryId.value === memoryId ? "" : memoryId;
    await loadMemoryHistory(expandedMemoryId.value);
  }

  async function loadMemoryHistory(memoryId: string) {
    const token = ++historyRequest;
    memoryHistory.value = [];
    memoryHistoryError.value = '';
    memoryHistoryLoading.value = false;
    if (!memoryId) return;
    const targetSession = sessionId.value;
    memoryHistoryLoading.value = true;
    try {
      const history = await api.getMemoryHistory(targetSession, memoryId);
      if (token === historyRequest && sessionId.value === targetSession) memoryHistory.value = history;
    } catch (err) {
      if (token === historyRequest) memoryHistoryError.value = readableError(err);
    } finally {
      if (token === historyRequest) memoryHistoryLoading.value = false;
    }
  }

  function toggleSlotDetails(slotKey: string) {
    expandedSlotKey.value = expandedSlotKey.value === slotKey ? "" : slotKey;
  }

  return {
    memoryHistory, memoryHistoryLoading, memoryHistoryError,
    requestRemoveMemoryItem,
    memorySaving,
    applyProfileNote,
    manualNoteDraft,
    memoryFilter,
    editingMemoryId,
    memoryDraft,
    expandedMemoryId,
    expandedSlotKey,
    stateExpanded,
    bondExpanded,
    includedSlots,
    excludedSlots,
    filteredMemories,
    memoryCounts,
    memoryDiagnostics,
    postprocessStatus,
    postprocessStatusLabel,
    postprocessStages,
    postprocessDetail,
    saveMemoryNote,
    toggleFreeze,
    startEditMemory,
    cancelEditMemory,
    saveMemoryItem,
    removeMemoryItem,
    toggleMemoryDetails,
    toggleSlotDetails
  };
}
