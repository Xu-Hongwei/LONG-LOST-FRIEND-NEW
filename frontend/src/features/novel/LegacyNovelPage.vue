<script setup lang="ts">
import { computed, ref, toRef, watch } from "vue";
import type { CharacterCard, ChatMessage, StoryPane } from "../../types";
import {
  canvasActionChainFields,
  novelChapterStatusOptions,
  sceneCardFields
} from "./constants";
import { canvasFieldText } from "./canvas";
import { useStoryCanvas } from "./useStoryCanvas";
import { formatNovelChapterTitle } from "./chapterTitle";
import { useNovelProgress } from "./useNovelProgress";
import { useNovelProject } from "./useNovelProject";
import { useNovelInstruction } from "./useNovelInstruction";
import { useNovelProjectActions } from "./useNovelProjectActions";
import { useShortNovel } from "./useShortNovel";
import { useLegacyNovelSession } from './useLegacyNovelSession';
import CanvasChaptersView from "./CanvasChaptersView.vue";
import CanvasFlowView from "./CanvasFlowView.vue";
import CanvasScenesView from "./CanvasScenesView.vue";
import CanvasThreadsView from "./CanvasThreadsView.vue";
import NovelRail from "./NovelRail.vue";
import ProjectChapterEditor from "./ProjectChapterEditor.vue";
import ProjectChapterProgress from "./ProjectChapterProgress.vue";
import ProjectEmptyState from "./ProjectEmptyState.vue";
import ProjectSettingsDrawer from "./ProjectSettingsDrawer.vue";
import QuickDraftPanel from "./QuickDraftPanel.vue";
import StoryCanvasHeader from "./StoryCanvasHeader.vue";
import StoryBiblePanel from "./StoryBiblePanel.vue";

const props = defineProps<{
  active: boolean;
  sessionId: string;
  activeCharacter: CharacterCard | null;
  messages: ChatMessage[];
  storyPane: StoryPane | null;
  storyBusy: boolean;
  storyError: string;
  storyRefreshInterval: number;
}>();
const emit = defineEmits<{ 'refresh-story': []; 'focus-change': [value: boolean]; writing: [] }>();
const sessionId = toRef(props, 'sessionId');
const activeCharacter = computed(() => props.activeCharacter);
const busy = ref(false);
const error = ref('');
const novelStudioMode = ref<"select" | "quick" | "project">('select');
const refreshStoryTags = () => emit('refresh-story');
const {
  novelProgressStage,
  novelProgressPercent,
  novelProgressDetail,
  showActiveNovelProgress,
  novelProgressLabel,
  novelStepClass,
  clearNovelProgressTimers,
  setNovelProgress,
  applyChapterGenerationProgress,
  chapterUsedLocalFallback,
  chapterPostprocessStatus,
  chapterHasBackgroundPostprocess,
  beginNovelProgress
} = useNovelProgress(novelStudioMode);
const {
  novelProjects,
  activeNovelProjectId,
  activeNovelChapterId,
  novelProjectBusy,
  projectDraft,
  activeNovelProject,
  activeNovelChapter,
  chapterDraft,
  chapterInstruction,
  projectChapterTargetLength,
  isOptimizingInstruction,
  instructionOptimizationNote,
  continuityReport,
  chapterVersions,
  displayedChapterVersions,
  storyBibleEntries,
  projectMaterialGroups,
  novelProjectStats,
  activeChapterWordCount,
  chapterLengthRatio,
  chapterLengthGuide,
  chapterQualityDiagnosis,
  editorUpdatedLabel,
  chapterDraftNotice,
  chapterDraftDirty,
  discardActiveChapterDraft,
  bindStoryCanvasContext,
  syncProjectDraft,
  rememberChapterInstruction,
  clearReorderedChapterInstructionCache,
  chapterDraftForApi,
  syncChapterDraft,
  markChapterDraftSaved,
  discardChapterDrafts,
  replaceNovelProject,
  novelChapterStatusLabel
} = useNovelProject(activeCharacter);
const {
  storyCanvasView,
  storyCanvasDraft,
  canvasBuildStage,
  canvasBuildPercent,
  canvasBuildActionLabel,
  canvasFlowMetrics,
  canvasSourceLabel,
  canvasBuildSummary,
  canvasBuildProgressLabel,
  isInitialCanvasRebuildLocked,
  activeCanvasChapter,
  activeCanvasScenes,
  activeCanvasEvent,
  activeCanvasActionChain,
  activeNovelPriorStateEntries,
  novelStateSummary,
  novelStateOpenThreads,
  novelStateLastHandoff,
  novelStateLastHandoffText,
  syncStoryCanvasDraft,
  canvasChapterTitle,
  canvasBuildStepClass,
  clearCanvasBuildTimers,
  beginCanvasBuildFlow,
  finishCanvasBuildFlow
} = useStoryCanvas(activeNovelProject, activeNovelChapter);
bindStoryCanvasContext({
  activeCanvasChapter,
  storyCanvasDraft,
  syncStoryCanvasDraft
});
const { applyOptimizedChapterInstruction } = useNovelInstruction({
  activeNovelProject,
  activeNovelChapter,
  chapterDraft,
  chapterInstruction,
  projectChapterTargetLength,
  isOptimizingInstruction,
  instructionOptimizationNote,
  activeCanvasChapter,
  activeChapterWordCount,
  chapterLengthRatio,
  novelStateLastHandoff,
  novelStateSummary,
  novelStateOpenThreads,
  activeNovelPriorStateEntries,
  chapterQualityDiagnosis,
  rememberChapterInstruction
});
const {
  novelMessageLimit,
  novelTargetLength,
  novelPerspective,
  novelForm,
  novelFidelity,
  novelAtmosphere,
  novelResult,
  novelResultSourceLabel,
  novelResultControlLabel,
  generateNovelDraft,
  clearNovelResult,
  downloadNovelMarkdown
} = useShortNovel({
  sessionId,
  busy,
  error,
  novelStudioMode,
  beginNovelProgress,
  clearNovelProgressTimers,
  setNovelProgress
});
const novelFocusMode = ref(false);
const novelEditorFont = ref<"serif" | "sans">("serif");
const {
  projectDraftGenerating,
  projectDraftDiagnostics,
  activeSceneToChapterDraft,
  selectCanvasChapter,
  loadNovelProjects,
  selectNovelProject,
  setNovelStudioMode,
  startProjectDraft,
  generateProjectDraft,
  selectNovelChapter,
  createLongNovelProject,
  saveNovelProject,
  deleteActiveNovelProject,
  rebuildStoryCanvas,
  saveStoryCanvas,
  addNovelChapter,
  deleteActiveNovelChapter,
  saveNovelChapter,
  generateActiveChapter,
  checkActiveContinuity,
  createEventPoolEvent,
  editEventPoolEvent,
  retireEventPoolEventAction,
  deleteEventPoolEventAction,
  bindEventToActiveChapter,
  clearActiveChapterEventBinding,
  rebindActiveChapterEventFromPrompt,
  restoreVersion,
  deleteVersion,
  unlockNovelProgress
} = useNovelProjectActions({
  sessionId,
  activeCharacter,
  novelStudioMode,
  novelFocusMode,
  error,
  novelProjects,
  activeNovelProjectId,
  activeNovelChapterId,
  novelProjectBusy,
  projectDraft,
  activeNovelProject,
  activeNovelChapter,
  chapterDraft,
  chapterInstruction,
  projectChapterTargetLength,
  continuityReport,
  chapterVersions,
  storyCanvasDraft,
  activeCanvasChapter,
  isInitialCanvasRebuildLocked,
  canvasBuildStage,
  novelProgressStage,
  novelProgressPercent,
  novelProgressDetail,
  syncProjectDraft,
  syncChapterDraft,
  markChapterDraftSaved,
  discardChapterDrafts,
  replaceNovelProject,
  rememberChapterInstruction,
  clearReorderedChapterInstructionCache,
  chapterDraftForApi,
  syncStoryCanvasDraft,
  beginCanvasBuildFlow,
  finishCanvasBuildFlow,
  clearCanvasBuildTimers,
  beginNovelProgress,
  clearNovelProgressTimers,
  setNovelProgress,
  applyChapterGenerationProgress,
  chapterUsedLocalFallback,
  chapterHasBackgroundPostprocess,
  chapterPostprocessStatus
});

// The parent mounts this page only on first entry, then retains it while hidden.
// Retaining the instance protects unsaved project/canvas inputs as well as chapter drafts.
useLegacyNovelSession(sessionId, toRef(props, 'active'), () => {
  novelProjects.value = [];
  activeNovelProjectId.value = '';
  activeNovelChapterId.value = '';
  syncProjectDraft(null);
  syncChapterDraft(null, true);
  chapterVersions.value = [];
  continuityReport.value = null;
  error.value = '';
}, loadNovelProjects);
watch(novelFocusMode, value => emit('focus-change', value), { immediate: true });
function downloadNovelProjectMarkdown() {
  if (!activeNovelProject.value) return;
  const project = activeNovelProject.value;
  const chapters = project.chapters.map((chapter) => [
    `## ${formatNovelChapterTitle(chapter.chapter_order, chapter.title)}`,
    "",
    chapter.summary,
    "",
    chapter.body || "_未写正文_"
  ].join("\n")).join("\n\n");
  const markdown = [
    `# ${project.title}`,
    "",
    `类型：${project.genre}`,
    `基调：${project.tone}`,
    `主角：${project.protagonist}`,
    "",
    "## 世界观",
    project.worldview,
    "",
    "## 关系设定",
    project.relationship_setup,
    "",
    "## 大纲",
    project.outline,
    "",
    chapters
  ].join("\n");
  const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `${project.title || "小说项目"}.md`;
  anchor.click();
  URL.revokeObjectURL(url);
}
</script>

<template>
    <section class="novel-panel project-mode">
      <header class="novel-header">
        <div>
          <p class="eyebrow">Novel Studio</p>
          <h2>短篇与旧项目</h2>
          <p>这里保留短篇生成与旧长篇编辑。新的长篇写作请进入小说工坊，旧作品可在那里预览并迁移。</p>
        </div>
        <div class="novel-header-tools">
          <button type="button" class="ghost" @click="emit('writing')">进入小说工坊</button>
          <div v-if="novelStudioMode !== 'select'" class="novel-mode-tabs" aria-label="小说模式">
            <button type="button" :class="{ active: novelStudioMode === 'quick' }" @click="setNovelStudioMode('quick')">短篇</button>
            <button type="button" :class="{ active: novelStudioMode === 'project' }" @click="setNovelStudioMode('project')">长篇</button>
            <button type="button" class="ghost muted" @click="setNovelStudioMode('select')">选择</button>
          </div>
          <div v-if="novelStudioMode === 'project'" class="novel-stats">
            <span>{{ novelProjectStats.chapters }} 章</span>
            <span>{{ novelProjectStats.materials }} 条素材</span>
            <span>{{ novelProjectStats.words }} 字</span>
          </div>
          <div v-if="novelStudioMode === 'project'" class="editor-toggles">
            <button type="button" class="ghost muted" :class="{ active: novelEditorFont === 'serif' }" @click="novelEditorFont = 'serif'">宋体</button>
            <button type="button" class="ghost muted" :class="{ active: novelEditorFont === 'sans' }" @click="novelEditorFont = 'sans'">黑体</button>
            <button type="button" class="ghost muted focus-toggle" @click="novelFocusMode = !novelFocusMode">
              {{ novelFocusMode ? "退出专注" : "专注" }}
            </button>
          </div>
        </div>
      </header>

      <section v-if="novelStudioMode === 'select'" class="novel-mode-select">
        <button type="button" class="novel-mode-card" @click="setNovelStudioMode('quick')">
          <span class="eyebrow">Quick Draft</span>
          <strong>生成短篇</strong>
          <em>只显示短篇参数、生成进度和成稿预览。适合把当前会话快速改成短篇、番外或第一章。</em>
          <i>进入短篇生成</i>
        </button>
        <button type="button" class="novel-mode-card accent" @click="setNovelStudioMode('project')">
          <span class="eyebrow">Project Mode</span>
          <strong>编辑旧长篇</strong>
          <em>只显示项目、章节编辑、Story Bible、素材库和版本记录。适合连续写作与回滚。</em>
          <i>进入旧长篇项目</i>
        </button>
      </section>

      <section v-else class="novel-layout novel-project-layout" :class="`mode-${novelStudioMode}`">
        <NovelRail
          v-model:novel-form="novelForm"
          v-model:novel-perspective="novelPerspective"
          v-model:novel-fidelity="novelFidelity"
          v-model:novel-atmosphere="novelAtmosphere"
          :novel-studio-mode="novelStudioMode"
          :busy="busy"
          :session-id="sessionId"
          :message-count="messages.length"
          :novel-project-busy="novelProjectBusy"
          :novel-projects="novelProjects"
          :active-novel-project="activeNovelProject"
          :active-novel-project-id="activeNovelProjectId"
          :active-novel-chapter-id="activeNovelChapterId"
          :novel-chapter-status-label="novelChapterStatusLabel"
          @generate-quick="generateNovelDraft"
          @start-project-draft="startProjectDraft"
          @select-project="selectNovelProject"
          @delete-project="deleteActiveNovelProject"
          @add-chapter="addNovelChapter"
          @select-chapter="selectNovelChapter"
        />

        <article class="novel-desk" :class="{ 'quick-desk': novelStudioMode === 'quick' }">
          <QuickDraftPanel
            v-if="novelStudioMode === 'quick'"
            :show-progress="showActiveNovelProgress"
            :novel-result="novelResult"
            :novel-result-source-label="novelResultSourceLabel"
            :novel-result-control-label="novelResultControlLabel"
            :busy="busy"
            :session-id="sessionId"
            :message-count="messages.length"
            @download-markdown="downloadNovelMarkdown"
            @clear-result="clearNovelResult"
            @generate-quick="generateNovelDraft"
          />

          <ProjectEmptyState
            v-if="novelStudioMode === 'project' && !activeNovelProject"
            v-model:project-draft="projectDraft"
            :novel-project-busy="novelProjectBusy"
            :project-draft-generating="projectDraftGenerating"
            :project-draft-diagnostics="projectDraftDiagnostics"
            :story-busy="storyBusy"
            :session-id="sessionId"
            @create-project="createLongNovelProject"
            @generate-project-draft="generateProjectDraft"
            @refresh-story-tags="refreshStoryTags()"
          />

          <ProjectSettingsDrawer
            v-if="novelStudioMode === 'project' && activeNovelProject"
            v-model:project-draft="projectDraft"
            :novel-project-busy="novelProjectBusy"
            :has-active-project="Boolean(activeNovelProject)"
            @save-project="saveNovelProject"
          />

          <section v-if="novelStudioMode === 'project' && activeNovelProject" class="story-canvas-panel">
            <StoryCanvasHeader
              v-model:story-canvas-view="storyCanvasView"
              :canvas-build-summary="canvasBuildSummary"
              :canvas-build-action-label="canvasBuildActionLabel"
              :novel-project-busy="novelProjectBusy"
              :is-initial-canvas-rebuild-locked="isInitialCanvasRebuildLocked"
              :has-active-canvas-scenes="Boolean(activeCanvasScenes.length)"
              @rebuild-canvas="rebuildStoryCanvas"
              @save-canvas="saveStoryCanvas"
              @apply-to-chapter="activeSceneToChapterDraft"
            />
            <p v-if="storyCanvasDraft.pending_plan && storyCanvasView !== 'chapters'" role="status">
              新规划尚未采用，当前计划已保留。
              <button type="button" @click="storyCanvasView = 'chapters'">查看检查结果与草案</button>
            </p>
            <CanvasFlowView
              v-if="storyCanvasView === 'flow'"
              :canvas-build-summary="canvasBuildSummary"
              :canvas-flow-metrics="canvasFlowMetrics"
              :canvas-source-label="canvasSourceLabel"
              :canvas-build-stage="canvasBuildStage"
              :canvas-build-progress-label="canvasBuildProgressLabel"
              :canvas-build-percent="canvasBuildPercent"
              :canvas-build-step-class="canvasBuildStepClass"
              :story-canvas="storyCanvasDraft"
              :event-pool="storyCanvasDraft.event_pool"
              :active-canvas-chapter="activeCanvasChapter"
              :novel-state-summary="novelStateSummary"
              :novel-state-last-handoff-text="novelStateLastHandoffText"
              :novel-state-open-threads="novelStateOpenThreads"
              :novel-project-busy="novelProjectBusy"
              @add-event="createEventPoolEvent"
              @edit-event="editEventPoolEvent"
              @retire-event="retireEventPoolEventAction"
              @delete-event="deleteEventPoolEventAction"
              @bind-event="bindEventToActiveChapter"
            />
            <CanvasChaptersView
              v-else-if="storyCanvasView === 'chapters'"
              :pending-plan="storyCanvasDraft.pending_plan"
              :chapters="storyCanvasDraft.chapters"
              :active-canvas-chapter-id="activeCanvasChapter?.id || ''"
              :canvas-action-chain-fields="canvasActionChainFields"
              :novel-chapter-status-label="novelChapterStatusLabel"
              :canvas-field-text="canvasFieldText"
              @select-chapter="selectCanvasChapter"
            />
            <CanvasScenesView
              v-else-if="storyCanvasView === 'scenes'"
              :scenes="storyCanvasDraft.scenes"
              :canvas-chapter-title="canvasChapterTitle"
              :canvas-field-text="canvasFieldText"
            />
            <CanvasThreadsView
              v-else-if="storyCanvasView === 'threads'"
              :threads="storyCanvasDraft.threads"
              :canvas-chapter-title="canvasChapterTitle"
            />
          </section>

          <ProjectChapterProgress
            v-if="showActiveNovelProgress && novelStudioMode === 'project'"
            :novel-progress-label="novelProgressLabel"
            :novel-progress-percent="novelProgressPercent"
            :novel-project-busy="novelProjectBusy"
            :novel-progress-stage="novelProgressStage"
            :novel-step-class="novelStepClass"
            @unlock-progress="unlockNovelProgress"
          />

          <ProjectChapterEditor
            v-if="novelStudioMode === 'project' && activeNovelChapter"
            v-model:chapter-draft="chapterDraft"
            v-model:chapter-instruction="chapterInstruction"
            v-model:project-chapter-target-length="projectChapterTargetLength"
            :active-novel-chapter="activeNovelChapter"
            :active-canvas-chapter="activeCanvasChapter"
            :active-canvas-event="activeCanvasEvent"
            :active-canvas-action-chain="activeCanvasActionChain"
            :scene-card-fields="sceneCardFields"
            :novel-chapter-status-options="novelChapterStatusOptions"
            :novel-project-busy="novelProjectBusy"
            :is-optimizing-instruction="isOptimizingInstruction"
            :chapter-length-guide="chapterLengthGuide"
            :chapter-length-ratio="chapterLengthRatio"
            :active-chapter-word-count="activeChapterWordCount"
            :instruction-optimization-note="instructionOptimizationNote"
            :novel-editor-font="novelEditorFont"
            :active-chapter-status-label="novelChapterStatusLabel(activeNovelChapter?.status)"
            :editor-updated-label="editorUpdatedLabel"
            :chapter-draft-notice="chapterDraftNotice"
            :chapter-draft-dirty="chapterDraftDirty"
            @discard-draft="discardActiveChapterDraft"
            @check-continuity="checkActiveContinuity"
            @save-chapter="saveNovelChapter"
            @delete-chapter="deleteActiveNovelChapter"
            @generate-chapter="generateActiveChapter"
            @optimize-instruction="applyOptimizedChapterInstruction"
            @clear-event-binding="clearActiveChapterEventBinding"
            @rebind-event="rebindActiveChapterEventFromPrompt"
          />

          <p v-if="novelStudioMode === 'quick' && messages.length < 2" class="empty">当前会话消息太少，先聊几轮再生成。</p>
          <p v-if="error || storyError" class="error">{{ error || storyError }}</p>
        </article>

        <StoryBiblePanel
          v-if="novelStudioMode === 'project'"
          :story-pane="storyPane"
          :story-busy="storyBusy"
          :session-id="sessionId"
          :story-auto-refresh-user-interval="storyRefreshInterval"
          :has-active-novel-project="Boolean(activeNovelProject)"
          :active-novel-project="activeNovelProject"
          :story-bible-entries="storyBibleEntries"
          :project-material-groups="projectMaterialGroups"
          :continuity-report="continuityReport"
          :displayed-chapter-versions="displayedChapterVersions"
          :novel-project-busy="novelProjectBusy"
          :message-count="messages.length"
          :error="error || storyError"
          @refresh-story-tags="refreshStoryTags()"
          @download-project="downloadNovelProjectMarkdown"
          @restore-version="restoreVersion"
          @delete-version="deleteVersion"
        />
      </section>
    </section>

</template>
