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
  const savedCharacterId = ref("");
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
  }

  function useTemplate(card: CharacterCard) {
    invalidateRequest();
    editingCharacterId.value = "";
    savedCharacterId.value = "";
    error.value = "";
    Object.assign(draft, cardToDraft(card));
  }

  function editCharacter(card: CharacterCard) {
    invalidateRequest();
    editingCharacterId.value = card.id;
    savedCharacterId.value = "";
    error.value = "";
    Object.assign(draft, cardToDraft(card));
  }

  async function save() {
    if (!canSave.value || busy.value) return null;
    const ticket = ++requestId;
    busy.value = true;
    error.value = "";
    try {
      const result = editingCharacterId.value
        ? await updateCharacter(editingCharacterId.value, draftToWritePayload(draft, visitorId.value))
        : await createCharacter(draftToWritePayload(draft, visitorId.value));
      if (ticket !== requestId) return null;
      editingCharacterId.value = result.id;
      savedCharacterId.value = result.id;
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
