<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref, watch } from "vue";
import {
  getStoryPane,
  refreshStoryPane
} from "./features/chat/api";
import ContextBrief from "./components/ContextBrief.vue";
import ChatPanel from "./features/chat/ChatPanel.vue";
import { useChatSession } from "./features/chat/useChatSession";
import ChatMemoryPanel from "./features/relationship/ChatMemoryPanel.vue";
import CharacterInsightsPanel from "./features/relationship/CharacterInsightsPanel.vue";
import { resolveVisitor } from "./features/chat/api";
import CharacterWorkshopPanel from "./features/characters/CharacterWorkshopPanel.vue";
import LoveTestPanel from "./features/relationship/personalityTest/LoveTestPanel.vue";
import { useLoveTest } from "./features/relationship/personalityTest/useLoveTest";
import { useRelationshipMemory } from "./features/relationship/useRelationshipMemory";
import type { StoryPane } from "./types";

const VISITOR_KEY = "campus-pulse-lite-visitor";
const NovelWorkspace = defineAsyncComponent(() => import("./features/novel/workspace/NovelWorkspace.vue"));
const LegacyNovelPage = defineAsyncComponent(() => import("./features/novel/LegacyNovelPage.vue"));
const legacyNovelVisited = ref(false);
const legacyNovelFocus = ref(false);
const workspaceRef = ref<{ canLeave: () => boolean } | null>(null);
const workshopRef = ref<{ canLeave: () => boolean } | null>(null);
const CHARACTER_KEY = "campus-pulse-lite-character";
const STORY_AUTO_REFRESH_USER_INTERVAL = 6;

type PageKey = "chat" | "characters" | "love-test" | "novel" | "writing";
type StoryRefreshOptions = { silent?: boolean };
const currentPage = ref<PageKey>(window.location.hash === "#writing" ? "writing" : "chat");
const {
  visitorId,
  chatPanelRef,
  characters,
  selectedCharacterId,
  activeCharacter,
  sessionId,
  messages,
  draft,
  busy,
  error,
  canSend,
  postprocessNotice,
  memoryPane,
  promptSlots,
  characterState,
  characterBond,
  initializeChatSession,
  retrySession,
  switchVisitor,
  openSession,
  selectCharacter,
  refreshCharacters,
  submit,
  exportDebugBundle
} = useChatSession({
  visitorKey: VISITOR_KEY,
  characterKey: CHARACTER_KEY,
  onVisitorChanged: (id) => refreshLoveTestForVisitor(id),
  onSessionOpened: loadSessionSideEffects,
  onAfterUserMessage: maybeAutoRefreshStoryTags
});
const {
  loveAnswers,
  loveGender,
  showLoveResultModal,
  loveProgress,
  loveProgressPercent,
  loveDimensionEntries,
  loveResult,
  selectedLoveDetail,
  loveProfileImageUrl,
  hasCompleteLoveTest,
  loveBarWidth,
  answerLoveQuestion,
  resetLoveTest,
  setLoveGender,
  refreshLoveTestForVisitor,
  saveLoveResultImage
} = useLoveTest(visitorId.value);
const {
  manualNoteDraft,
  memorySaving,
  applyProfileNote,
  memoryFilter,
  editingMemoryId,
  memoryDraft,
  expandedMemoryId,
  memoryHistory, memoryHistoryLoading, memoryHistoryError,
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
  requestRemoveMemoryItem,
  toggleMemoryDetails,
  toggleSlotDetails
} = useRelationshipMemory(sessionId, memoryPane, promptSlots, busy, error);
const storyPane = ref<StoryPane | null>(null);
const storyBusy = ref(false);
const storyError = ref('');
const storyRefreshCountsBySession = ref<Record<string, number>>({});
const energyPercent = computed(() => Math.round((characterState.value?.energy || 0) * 100));
const resonancePercent = computed(() => Math.round((characterState.value?.resonance || 0) * 100));
const bondPercent = computed(() => Math.round((characterBond.value?.resonance_base || 0) * 100));

function setPage(page: PageKey) {
  if (currentPage.value === "characters" && page !== "characters" && workshopRef.value && !workshopRef.value.canLeave()) return;
  if (currentPage.value === "writing" && page !== "writing" && workspaceRef.value && !workspaceRef.value.canLeave()) return;
  if (page === 'novel') legacyNovelVisited.value = true;
  currentPage.value = page;
  window.history.replaceState(null, "", page === "writing" ? "#writing" : window.location.pathname);
  if (page !== "writing" && !sessionId.value) void initializeChatSession();
}

async function initializeWritingIdentity() {
  try { const resolved = await resolveVisitor(visitorId.value); visitorId.value = resolved.visitor_id; localStorage.setItem(VISITOR_KEY, resolved.visitor_id); }
  catch (err) { error.value = readableError(err); }
}

async function refreshWorkshopCharacters(preferredCharacterId = "") {
  await refreshCharacters(preferredCharacterId || selectedCharacterId.value);
}

async function startChatWithCharacter(characterId: string) {
  if (workshopRef.value && !workshopRef.value.canLeave()) return;
  selectedCharacterId.value = characterId;
  currentPage.value = "chat";
  await openSession();
}

function readableError(err: unknown) {
  return err instanceof Error ? err.message : String(err);
}

let sessionView = 0;
watch(sessionId, () => {
  sessionView++;
  storyPane.value = null;
  storyBusy.value = false;
  storyError.value = '';
}, { flush: "sync" });

async function applyLoveProfileToMemory() {
  if (!loveResult.value) return;
  const result = loveResult.value;
  const saved = await applyProfileNote(`[恋爱人格测试] ${result.memoryLine} 核心需求：${result.relationshipNeed} 角色互动建议：${result.partnerCue}`);
  if (saved && currentPage.value === "love-test") currentPage.value = "chat";
}

async function changeVisitor(event: Event) {
  const input = event.target as HTMLInputElement;
  const next = input.value.trim();
  if (currentPage.value === "characters" && next !== visitorId.value && workshopRef.value && !workshopRef.value.canLeave()) {
    input.value = visitorId.value;
    return;
  }
  if (currentPage.value === "writing") {
    visitorId.value = next;
    await initializeWritingIdentity();
  } else {
    await switchVisitor(next);
  }
  input.value = visitorId.value;
}

onMounted(() => {
  if (currentPage.value === "writing") void initializeWritingIdentity();
  else void initializeChatSession();
});

async function loadSessionSideEffects(targetSessionId: string, isCurrent: () => boolean) {
  storyPane.value = null;
  try {
    const pane = await getStoryPane(targetSessionId);
    if (!isCurrent()) return;
    storyPane.value = pane;
  } catch (err) {
    if (!isCurrent()) return;
    storyPane.value = {
      session_id: targetSessionId,
      items: [],
      diagnostics: { error: readableError(err) },
    };
  }
  rememberStoryRefreshCountForSession(currentUserMessageCount());
}

function currentUserMessageCount() {
  return messages.value.filter((message) => message.role === "user").length;
}

function lastStoryRefreshCountForSession() {
  return storyRefreshCountsBySession.value[sessionId.value] || 0;
}

function rememberStoryRefreshCountForSession(count: number) {
  if (!sessionId.value) return;
  storyRefreshCountsBySession.value = {
    ...storyRefreshCountsBySession.value,
    [sessionId.value]: count
  };
}

async function maybeAutoRefreshStoryTags() {
  if (!sessionId.value || storyBusy.value) return;
  const userMessageCount = currentUserMessageCount();
  const newUserMessages = userMessageCount - lastStoryRefreshCountForSession();
  if (newUserMessages < STORY_AUTO_REFRESH_USER_INTERVAL) return;
  rememberStoryRefreshCountForSession(userMessageCount);
  await refreshStoryTags({ silent: true });
}

async function refreshStoryTags(options: StoryRefreshOptions = {}) {
  if (!sessionId.value || storyBusy.value) return;
  const targetSession = sessionId.value;
  const targetView = sessionView;
  const isCurrent = () => sessionId.value === targetSession && sessionView === targetView;
  storyBusy.value = true;
  if (!options.silent) {
    storyError.value = "";
  }
  try {
    const pane = await refreshStoryPane(targetSession);
    if (!isCurrent()) return;
    storyPane.value = pane;
    rememberStoryRefreshCountForSession(currentUserMessageCount());
  } catch (err) {
    if (!options.silent && isCurrent()) {
      storyError.value = readableError(err);
    }
  } finally {
    if (isCurrent()) storyBusy.value = false;
  }
}

</script>

<template>
  <main class="shell" :class="{ 'test-shell': currentPage === 'characters' || currentPage === 'love-test' || currentPage === 'novel' || currentPage === 'writing', 'novel-focus-shell': currentPage === 'novel' && legacyNovelFocus }">
    <aside class="left-panel">
      <div class="brand">
        <span class="brand-mark"></span>
        <div>
          <h1>Campus Pulse Lite</h1>
          <p>persona memory lab</p>
        </div>
      </div>

      <nav class="page-nav">
        <button :class="{ active: currentPage === 'characters' }" @click="setPage('characters')">角色工坊</button>
        <button :class="{ active: currentPage === 'chat' }" @click="setPage('chat')">聊天</button>
        <button :class="{ active: currentPage === 'love-test' }" @click="setPage('love-test')">恋爱人格测试</button>
        <button :class="{ active: currentPage === 'writing' }" @click="setPage('writing')">小说工坊</button>
        <button :class="{ active: currentPage === 'novel' }" @click="setPage('novel')">短篇与旧项目</button>
      </nav>

      <label v-if="currentPage === 'chat' || currentPage === 'characters' || currentPage === 'novel' || currentPage === 'writing'" class="field">
        <span>Visitor ID</span>
        <input :value="visitorId" @change="changeVisitor" spellcheck="false" />
      </label>

      <section v-if="currentPage === 'chat' || currentPage === 'novel'" class="character-list">
        <button
          v-for="character in characters"
          :key="character.id"
          class="character-row"
          :class="{ active: character.id === selectedCharacterId }"
          @click="selectCharacter(character.id)"
        >
          <span class="portrait" :style="{ '--accent': character.visual?.accent || '#8da2c8' }"></span>
          <span>
            <strong>{{ character.name }}</strong>
            <small>{{ character.archetype }}</small>
          </span>
        </button>
      </section>

      <ContextBrief
        v-if="currentPage !== 'writing'"
        :current-page="currentPage"
        :active-character="activeCharacter"
        :love-gender="loveGender"
        :love-result="loveResult"
        :love-profile-image-url="loveProfileImageUrl"
        :love-progress="loveProgress"
        :message-count="messages.length"
        :memory-pane="memoryPane"
        @set-love-gender="setLoveGender"
      />
    </aside>

    <ChatPanel
      v-if="currentPage === 'chat'"
      ref="chatPanelRef"
      v-model:draft="draft"
      :active-character="activeCharacter"
      :character-bond="characterBond"
      :bond-percent="bondPercent"
      :busy="busy"
      :messages="messages"
      :can-send="canSend"
      :postprocess-notice="postprocessNotice"
      :error="error"
      @submit="submit"
      @export="exportDebugBundle"
      @reload="retrySession"
    />

    <CharacterWorkshopPanel
      ref="workshopRef"
      v-else-if="currentPage === 'characters'"
      :visitor-id="visitorId"
      :characters="characters"
      :active-character-id="selectedCharacterId"
      @refresh="refreshWorkshopCharacters"
      @start-chat="startChatWithCharacter"
    />

    <LoveTestPanel
      v-else-if="currentPage === 'love-test'"
      v-model:show-result-modal="showLoveResultModal"
      :love-answers="loveAnswers"
      :love-progress="loveProgress"
      :love-progress-percent="loveProgressPercent"
      :has-complete-love-test="hasCompleteLoveTest"
      :love-dimension-entries="loveDimensionEntries"
      :love-result="loveResult"
      :love-gender="loveGender"
      :selected-love-detail="selectedLoveDetail"
      :love-profile-image-url="loveProfileImageUrl"
      :error="error"
      :busy="busy"
      :session-id="sessionId"
      :love-bar-width="loveBarWidth"
      @answer="answerLoveQuestion"
      @reset="resetLoveTest"
      @save-result-image="saveLoveResultImage"
      @apply-profile="applyLoveProfileToMemory"
    />

    <NovelWorkspace v-else-if="currentPage === 'writing'" ref="workspaceRef" :visitor-id="visitorId" @legacy="setPage('novel')" />

    <LegacyNovelPage
      v-if="legacyNovelVisited"
      v-show="currentPage === 'novel'"
      :active="currentPage === 'novel'"
      :session-id="sessionId"
      :active-character="activeCharacter"
      :messages="messages"
      :story-pane="storyPane"
      :story-busy="storyBusy"
      :story-error="storyError"
      :story-refresh-interval="STORY_AUTO_REFRESH_USER_INTERVAL"
      @refresh-story="refreshStoryTags()"
      @focus-change="legacyNovelFocus = $event"
      @writing="setPage('writing')"
    />

    <aside v-if="currentPage === 'chat'" class="right-panel">
      <CharacterInsightsPanel
        v-model:state-expanded="stateExpanded"
        v-model:bond-expanded="bondExpanded"
        :character-state="characterState"
        :character-bond="characterBond"
        :energy-percent="energyPercent"
        :resonance-percent="resonancePercent"
        :bond-percent="bondPercent"
      />

      <ChatMemoryPanel
        :busy="busy || !sessionId"
        :saving="memorySaving"
        v-model:manual-note-draft="manualNoteDraft"
        v-model:memory-filter="memoryFilter"
        v-model:memory-draft="memoryDraft"
        v-model:editing-memory-id="editingMemoryId"
        v-model:expanded-memory-id="expandedMemoryId"
        v-model:expanded-slot-key="expandedSlotKey"
        :memory-pane="memoryPane"
        :memory-counts="memoryCounts"
        :filtered-memories="filteredMemories"
        :memory-history="memoryHistory"
        :memory-history-loading="memoryHistoryLoading"
        :memory-history-error="memoryHistoryError"
        :memory-diagnostics="memoryDiagnostics"
        :postprocess-status="postprocessStatus"
        :postprocess-status-label="postprocessStatusLabel"
        :postprocess-detail="postprocessDetail"
        :postprocess-stages="postprocessStages"
        :included-slots="includedSlots"
        :excluded-slots="excludedSlots"
        @toggle-freeze="toggleFreeze"
        @save-memory-note="saveMemoryNote"
        @save-memory-item="saveMemoryItem"
        @cancel-edit-memory="cancelEditMemory"
        @start-edit-memory="startEditMemory"
        @remove-memory-item="requestRemoveMemoryItem"
        @toggle-memory-details="toggleMemoryDetails"
        @toggle-slot-details="toggleSlotDetails"
      />
    </aside>
  </main>
</template>
