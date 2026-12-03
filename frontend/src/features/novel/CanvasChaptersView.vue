<script setup lang="ts">
import type { StoryCanvas, StoryCanvasChapter } from "../../types";
import type { CanvasActionKey } from "./constants";
import { formatNovelChapterTitle } from "./chapterTitle";

defineProps<{
  chapters: StoryCanvasChapter[];
  pendingPlan?: StoryCanvas["pending_plan"];
  activeCanvasChapterId: string;
  canvasActionChainFields: { key: CanvasActionKey; label: string }[];
  novelChapterStatusLabel: (status?: string) => string;
  canvasFieldText: (value: unknown) => string;
}>();

defineEmits<{
  selectChapter: [chapter: StoryCanvasChapter];
}>();

function eventContractText(chapter: StoryCanvasChapter) {
  const contract = chapter.event_contract && typeof chapter.event_contract === "object"
    ? chapter.event_contract as Record<string, unknown>
    : null;
  if (!contract) return "";
  return [
    String(contract.time_anchor || "").trim(),
    String(contract.place || "").trim(),
    String(contract.external_event || "").trim()
  ].filter(Boolean).join(" · ");
}

function promiseTargetsText(chapter: StoryCanvasChapter) {
  return (chapter.promise_targets || []).slice(0, 4).join(" / ");
}

function continuityText(chapter: StoryCanvasChapter, key: "continuity_hits" | "continuity_risks") {
  const contract = chapter.event_contract && typeof chapter.event_contract === "object"
    ? chapter.event_contract as Record<string, unknown>
    : null;
  const value = contract?.[key];
  return Array.isArray(value) ? value.map(String).filter(Boolean).slice(0, 3).join(" / ") : "";
}
</script>

<template>
  <aside v-if="pendingPlan" class="canvas-card" role="status">
    <strong>新规划尚未采用，当前计划已保留</strong>
    <p v-if="pendingPlan.report.repair?.attempts">已尝试一次自动修订，仍未通过完整验收。请复核草案后调整规划。</p>
    <p v-if="pendingPlan.storage_note">{{ pendingPlan.storage_note }}</p>
    <p v-for="(issue, index) in pendingPlan.report.issues" :key="index">{{ issue }}</p>
    <details>
      <summary>查看待复核草案</summary>
      <article v-for="chapter in pendingPlan.proposal.chapters || []" :key="chapter.id">
        <strong>{{ formatNovelChapterTitle(chapter.chapter_order, chapter.title) }}</strong>
        <p>{{ chapter.goal }}</p>
      </article>
    </details>
    <p>可调整大纲或当前计划后重新规划。草案内容不会自动用于正文生成。</p>
  </aside>
  <div class="canvas-card-grid">
    <article
      v-for="chapter in chapters"
      :key="chapter.id"
      class="canvas-card"
      :class="{ active: activeCanvasChapterId === chapter.id }"
      @click="$emit('selectChapter', chapter)"
    >
      <div class="canvas-card-title">
        <strong>{{ formatNovelChapterTitle(chapter.chapter_order, chapter.title) }}</strong>
        <span>{{ novelChapterStatusLabel(chapter.status) }} · {{ chapter.target_length }} 字</span>
      </div>
      <div class="canvas-read-grid">
        <article v-if="chapter.planning?.locked || chapter.planning?.needs_review">
          <span>规划状态</span>
          <p>{{ chapter.planning?.locked ? "已有计划已保护，自动规划会保留。" : "" }}{{ chapter.planning?.needs_review ? "请复核本章安排与当前前文是否一致。" : "" }}</p>
        </article>
        <article>
          <span>剧情概述</span>
          <p>{{ canvasFieldText(chapter.goal) }}</p>
        </article>
        <article v-if="eventContractText(chapter)">
          <span>事件契约</span>
          <p>{{ eventContractText(chapter) }}</p>
        </article>
        <article v-if="chapter.chapter_drive || chapter.progression_role || promiseTargetsText(chapter)">
          <span>本章推进方式</span>
          <p>{{ [chapter.progression_role, chapter.chapter_drive, promiseTargetsText(chapter)].filter(Boolean).join(" · ") }}</p>
        </article>
        <article v-if="continuityText(chapter, 'continuity_hits') || continuityText(chapter, 'continuity_risks')">
          <span>连续性账本</span>
          <p>
            {{ continuityText(chapter, 'continuity_hits') ? `命中：${continuityText(chapter, 'continuity_hits')}` : "" }}
            {{ continuityText(chapter, 'continuity_risks') ? `风险：${continuityText(chapter, 'continuity_risks')}` : "" }}
          </p>
        </article>
        <article v-for="field in canvasActionChainFields" :key="field.key">
          <span>{{ field.label }}</span>
          <p>{{ canvasFieldText(chapter[field.key]) }}</p>
        </article>
      </div>
    </article>
  </div>
</template>
