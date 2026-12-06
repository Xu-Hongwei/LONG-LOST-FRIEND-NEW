import { computed, reactive, ref, watch, getCurrentScope, onScopeDispose } from "vue";
import type { CharacterCard } from "../../types";
import { createCharacter, deleteCharacter, generateCharacterDraft, updateCharacter } from "./api";
import {
  CHARACTER_SETTING_OPTIONS, cardToDraft, currentDraftTemplate, draftToWritePayload,
  groupCharactersBySetting, prepareGeneratedCard, rewriteDraftTemplate,
  type CharacterDraft, type CharacterDraftMode,
} from "./draft";

export function useCharacterWorkshop(visitorId: { value: string }, characters: { value: CharacterCard[] }) {
  const draft = reactive<CharacterDraft>(cardToDraft());
  const editingCharacterId = ref("");
  const generationPrompt = ref("");
  const draftMode = ref<CharacterDraftMode>("complete");
  const generationDiagnostics = ref<Record<string, unknown>>({});
  const generating = ref(false);
  const busy = ref(false);
  const error = ref("");
  const errorAction = ref<"generate" | "save" | "delete" | "">("");
  const savedCharacterId = ref("");
  const savedDraft = ref(JSON.stringify(draft));
  const isDirty = computed(() => JSON.stringify(draft) !== savedDraft.value);
  function canLeave(confirmLeave = (message: string) => window.confirm(message)) {
    return !(isDirty.value || busy.value) || confirmLeave("角色草稿尚未保存或请求仍在进行，离开将丢弃当前草稿。确定离开？");
  }
  function requestStartBlank() {
    if (canLeave()) startBlank();
  }
  function requestUseTemplate(card: CharacterCard) {
    if (canLeave()) useTemplate(card);
  }
  function requestEditCharacter(card: CharacterCard) {
    if (canLeave()) editCharacter(card);
  }
  async function requestRemove(character: CharacterCard, confirmDelete = (message: string) => window.confirm(message)) {
    if (busy.value || character.origin !== "custom") return false;
    if (!confirmDelete(`确定删除角色“${character.name}”？角色将从列表移除，当前没有撤销入口。`)) return false;
    return remove(character);
  }
  function beforeUnload(event: BeforeUnloadEvent) {
    if (!isDirty.value && !busy.value) return;
    event.preventDefault(); event.returnValue = "";
  }
  if (typeof window !== "undefined") {
    window.addEventListener("beforeunload", beforeUnload);
    if (getCurrentScope()) onScopeDispose(() => window.removeEventListener("beforeunload", beforeUnload));
  }
  let requestId = 0;
  function invalidateRequest() {
    requestId++;
    busy.value = false;
    generating.value = false;
    generationDiagnostics.value = {};
  }
  watch(() => visitorId.value, () => startBlank(), { flush: "sync" });
  if (getCurrentScope()) onScopeDispose(invalidateRequest);

  const customCharacters = computed(() => characters.value.filter((character) => character.origin === "custom"));
  const builtinCharacters = computed(() => characters.value.filter((character) => character.origin !== "custom"));
  const groupedCharacters = computed(() => groupCharactersBySetting(characters.value));
  const canSave = computed(() => Boolean(visitorId.value && draft.name.trim()));

  function startBlank() {
    invalidateRequest();
    editingCharacterId.value = "";
    savedCharacterId.value = "";
    error.value = "";
    Object.assign(draft, cardToDraft());
    savedDraft.value = JSON.stringify(draft);
  }

  function useTemplate(card: CharacterCard) {
    invalidateRequest();
    editingCharacterId.value = "";
    savedCharacterId.value = "";
    error.value = "";
    Object.assign(draft, cardToDraft(card));
    savedDraft.value = JSON.stringify(cardToDraft());
  }

  function editCharacter(card: CharacterCard) {
    invalidateRequest();
    editingCharacterId.value = card.id;
    savedCharacterId.value = "";
    error.value = "";
    Object.assign(draft, cardToDraft(card));
    savedDraft.value = JSON.stringify(draft);
  }

  async function save() {
    if (!canSave.value || busy.value) return null;
    const ticket = ++requestId;
    const submittedDraft = JSON.stringify(draft);
    busy.value = true;
    error.value = "";
    errorAction.value = "save";
    try {
      const result = editingCharacterId.value
        ? await updateCharacter(editingCharacterId.value, draftToWritePayload(draft, visitorId.value))
        : await createCharacter(draftToWritePayload(draft, visitorId.value));
      if (ticket !== requestId) return null;
      editingCharacterId.value = result.id;
      savedCharacterId.value = result.id;
      savedDraft.value = submittedDraft;
      return result;
    } catch (err) {
      if (ticket !== requestId) return null;
      error.value = err instanceof Error ? err.message : String(err);
      return null;
    } finally {
      if (ticket === requestId) busy.value = false;
    }
  }

  async function generateDraft() {
    const prompt = generationPrompt.value.trim();
    if (!visitorId.value || !prompt || busy.value || generating.value) return null;
    const ticket = ++requestId;
    const snapshot = JSON.stringify(draft);
    const currentEditingCharacterId = editingCharacterId.value;
    const currentSavedCharacterId = savedCharacterId.value;
    generating.value = true;
    busy.value = true;
    error.value = "";
    errorAction.value = "generate";
    generationDiagnostics.value = {};
    try {
      const template = draftMode.value === "rewrite" ? rewriteDraftTemplate(draft) : currentDraftTemplate(draft);
      const result = await generateCharacterDraft(
        visitorId.value,
        prompt,
        draft.setting_type,
        draft.setting_notes,
        draftMode.value,
        template
      );
      if (ticket !== requestId) return null;
      if (JSON.stringify(draft) !== snapshot) {
        error.value = "扩写期间草稿已修改，已保留当前输入。";
        return null;
      }
      generationDiagnostics.value = result.diagnostics || {};
      const character = prepareGeneratedCard(result.character, draft, prompt);
      Object.assign(draft, cardToDraft(character));
      editingCharacterId.value = currentEditingCharacterId;
      savedCharacterId.value = currentEditingCharacterId ? currentSavedCharacterId : "";
      return character;
    } catch (err) {
      if (ticket !== requestId) return null;
      error.value = err instanceof Error ? err.message : String(err);
      return null;
    } finally {
      if (ticket === requestId) {
        generating.value = false;
        busy.value = false;
      }
    }
  }

  async function remove(character: CharacterCard) {
    if (!visitorId.value || character.origin !== "custom" || busy.value) return false;
    const ticket = ++requestId;
    busy.value = true;
    error.value = "";
    errorAction.value = "delete";
    try {
      await deleteCharacter(character.id, visitorId.value);
      if (ticket !== requestId) return false;
      if (editingCharacterId.value === character.id) startBlank();
      return true;
    } catch (err) {
      if (ticket !== requestId) return false;
      error.value = err instanceof Error ? err.message : String(err);
      return false;
    } finally {
      if (ticket === requestId) busy.value = false;
    }
  }

  startBlank();

  return {
    errorAction,
    requestStartBlank,
    requestUseTemplate,
    requestEditCharacter,
    requestRemove,
    isDirty,
    canLeave,
    draft,
    editingCharacterId,
    generationPrompt,
    draftMode,
    generationDiagnostics,
    generating,
    busy,
    error,
    savedCharacterId,
    customCharacters,
    builtinCharacters,
    groupedCharacters,
    settingOptions: CHARACTER_SETTING_OPTIONS,
    canSave,
    startBlank,
    useTemplate,
    editCharacter,
    generateDraft,
    save,
    remove
  };
}
