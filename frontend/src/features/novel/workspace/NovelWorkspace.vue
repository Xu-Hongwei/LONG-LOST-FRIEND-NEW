<script setup lang="ts">
import { computed, ref, toRef } from "vue";
import { useWorkspace } from "./useWorkspace";
import { asConditions } from "./plan";
import { useWorkspaceFeedback } from "./useWorkspaceFeedback";
import { useChapterWorkflow, type ChapterArea } from "./useChapterWorkflow";
import { evidenceSpans } from "./facts";
import FactEditor from "./FactEditor.vue";
const props = defineProps<{ visitorId: string }>();
defineEmits<{ legacy: [] }>();
const w = useWorkspace(toRef(props, "visitorId"));
const feedback = useWorkspaceFeedback(w);
const workflow = useChapterWorkflow(w);
const planArea = ref<HTMLElement | null>(null), writingArea = ref<HTMLElement | null>(null);
const reviewArea = ref<HTMLElement | null>(null), confirmArea = ref<HTMLElement | null>(null);
const settingsArea = ref<HTMLElement | null>(null), draftArea = ref<HTMLElement | null>(null);
const factsArea = ref<HTMLElement | null>(null), tasksArea = ref<HTMLElement | null>(null);
const steps: { area: ChapterArea; label: string }[] = [
  { area: 'plan', label: '明确计划' }, { area: 'writing', label: '写作' },
  { area: 'review', label: '检查与修改' }, { area: 'confirm', label: '确认正文' },
];
function goTo(area: ChapterArea) {
  const element = { plan: planArea, writing: writingArea, review: reviewArea, confirm: confirmArea,
    settings: settingsArea, draft: draftArea, facts: factsArea, tasks: tasksArea }[area].value;
  if (!element) return;
  if (element instanceof HTMLDetailsElement) element.open = true;
  element.focus({ preventScroll: true });
  element.scrollIntoView({ behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' });
}
defineExpose({ canLeave: w.canLeave });
const { projects, legacyProjects, project, chapter, chapterId, draft, settings, projectTitle, newTitle, chapterTitle,
  busy, error, notice, operationArea, draftWarning, pendingDraft, preview, choices, history, dirty, planDirty, textDirty, settingsDirty, factDraft } = w;
const { activity, taskError, instruction, currentReview, currentFacts, reviewTask, hasNewText } = w.model;
const reviewProblems = computed(() => currentReview.value?.content.checks.filter(item => item.verdict !== 'passed') || []);
const reviewPassed = computed(() => currentReview.value?.content.checks.filter(item => item.verdict === 'passed') || []);
const detailSummary = computed(() => [draft.value.plan.sequence.some(s => s.trim()) ? '已填主要经过' : '',
  draft.value.plan.writing.pov.trim() || draft.value.plan.writing.style.trim() ? '已填写法' : '',
  draft.value.plan.scenes.length ? `${draft.value.plan.scenes.length} 个场景` : ''].filter(Boolean).join(' · '));
const taskNames: Record<string, string> = { generate: '生成草稿', review: '检查正文', revise: '按意见修改', extract_facts: '整理故事事实', correct_facts: '作者修正事实' };
const taskStatuses: Record<string, string> = { queued: '等待执行', running: '正在执行', succeeded: '结果已保存', failed: '执行失败', cancelled: '已取消', superseded: '输入已变更，结果未应用', interrupted: '服务中断，请重新发起' };
const verdicts: Record<string, string> = { passed: '通过', needs_changes: '需要修改', unavailable: '暂无法判断' };
const factKinds: Record<string, string> = { event: '已发生事件', knowledge: '人物认知或打算', open_thread: '未解决线索' };
function reviewLabel(id: string) {
  if (id === 'revision:author') return '作者修改要求：' + (currentReview.value?.content.targets?.find(t => t.id === id)?.text || '核对本轮作者意见');
  const labels: Record<string, string> = { goal: '本章目标', end_state: '结束状态', continuity: '设定与前文一致性', clue_consistency: '核心线索依据' };
  const plan = chapter.value?.selected_plan?.content;
  if (id.startsWith('requirement:')) return '完成条件：' + (plan?.requirements.find(r => 'requirement:' + r.id === id)?.text || '历史条件');
  if (id.startsWith('boundary:')) return '本章边界：' + (plan?.boundaries[Number(id.split(':')[1])] || '未注明');
  return labels[id] || (id.startsWith('end_state:') ? '结束条件 ' + id.split(':')[1] : '检查项');
}
function convertPlan() {
  try { draft.value.plan = asConditions(draft.value.plan); notice.value = '已整理为本机候选。请核对、拆分或合并条件，再保存并采用；原计划仍保留。'; }
  catch (e) { error.value = e instanceof Error ? e.message : String(e); }
}
function addRequirement() { draft.value.plan.requirements.push({ id: crypto.randomUUID(), text: '' }); }
const sequence = computed({ get: () => draft.value.plan.sequence.join("\n"), set: value => { draft.value.plan.sequence = value.split("\n"); } });
const boundaries = computed({ get: () => draft.value.plan.boundaries.join("\n"), set: value => { draft.value.plan.boundaries = value.split("\n"); } });
function addScene() { draft.value.plan.scenes.push({ id: crypto.randomUUID(), location: "", pov: "", participants: [], purpose: "", end_state: "" }); }
function participants(index: number, event: Event) { draft.value.plan.scenes[index].participants = (event.target as HTMLInputElement).value.split("、").filter(Boolean); }
function words(value: unknown) { return Array.isArray(value) ? value.join('、') : String(value || '未填写'); }
function localTime(value: string) { const date = new Date(value.replace(' ', 'T') + 'Z'); return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN'); }
</script>

<template>
  <section class="workspace-panel">
    <header class="workspace-header">
      <div><p class="eyebrow">Novel Studio</p><h2>小说工坊</h2><p class="muted">先明确这一章要完成什么，再写作、修改和采用。</p></div>
      <button class="ghost" @click="$emit('legacy')">短篇与旧版工坊</button>
    </header>
    <p v-if="!visitorId" role="status">正在建立本机身份…</p>
    <p v-if="error" class="error" role="alert">{{ error }} <button v-if="project" :disabled="busy" @click="w.open(project.id)">重新载入并核对</button></p>
    <p v-if="notice" class="workspace-notice" role="status">{{ notice }}</p>
    <p v-if="draftWarning" class="error" role="alert">{{ draftWarning }} <button @click="w.exportInput">导出当前输入</button></p>
    <div class="workspace-layout">
      <aside class="workspace-rail">
        <h3>我的作品</h3>
        <form @submit.prevent="w.create"><label>新作品名称<input v-model="newTitle" maxlength="120" :disabled="busy" placeholder="从一个故事开始" /></label><button :disabled="busy || !visitorId || !newTitle.trim() || !!pendingDraft">新建作品</button></form>
        <nav aria-label="作品列表"><button v-for="item in projects" :key="item.id" :class="{ active: item.id === project?.id }" :disabled="busy" @click="w.open(item.id)">{{ item.title }}</button></nav>
        <template v-if="project">
          <h3>章节</h3>
          <nav aria-label="章节列表"><button v-for="c in project.chapters" :key="c.id" :class="{ active: c.id === chapterId }" :disabled="busy" @click="w.selectChapter(c.id)"><span>{{ c.chapter_order }}. {{ c.working_version?.title || c.title }}</span><small>{{ c.dependency_status === 'stale' ? '前文待复核' : c.accepted_version_id ? '已采用' : c.working_version_id ? '草稿' : '待写' }}</small></button></nav>
          <form @submit.prevent="w.addChapter"><label>新章节名称<input v-model="chapterTitle" maxlength="120" :disabled="busy" /></label><button :disabled="busy || !chapterTitle.trim() || !!pendingDraft">新增章节</button></form>
          <details><summary>导出作品</summary><button @click="w.exportBook(true)">导出采用版</button><button @click="w.exportBook(false)">导出已保存草稿</button><p class="muted">未保存输入不计入作品导出；缺章会保留提示。</p><template v-if="project.origin"><button @click="w.exportArchive">下载旧作品完整归档</button><button v-if="chapter" @click="w.exportLegacyLocal">下载迁移前本机草稿</button></template></details>
        </template>
        <details v-if="legacyProjects.length"><summary>迁移旧作品（{{ legacyProjects.length }}）</summary><button v-for="item in legacyProjects" :key="item.id" :disabled="busy" @click="w.showPreview(item.id)">{{ item.title }} · 预览</button></details>
      </aside>

      <main class="workspace-main">
        <section v-if="preview" class="workspace-section migration-preview" aria-label="迁移预览">
          <h3>核对旧作品</h3><p>{{ preview.chapter_count }} 章，{{ preview.version_count }} 个历史版本。每章选择计划来源；正文默认作为草稿导入。</p>
          <p class="muted">采用基线需从第一章连续选择。迁移后从新工作区继续写作，原作品完整归档。</p>
          <p v-for="issue in preview.issues" :key="issue.location + issue.reason" class="error">需要处理：{{ issue.location }} · {{ issue.reason }}</p>
          <fieldset v-for="c in preview.chapters" :key="c.chapter_id" :disabled="busy"><legend>第 {{ c.chapter_order }} 章 · {{ c.body_characters }} 字</legend>
            <p v-if="c.conflicts.length" class="error">计划来源存在差异，请比较后选择。</p>
            <p>编辑器目标：{{ c.plan_sources.editor_goal || '未填写' }}</p><p>画布目标：{{ c.plan_sources.canvas_chapters.map(n => n.goal || '未填写').join('；') || '没有对应计划' }}</p>
            <details><summary>比较结束安排与场景</summary><p>编辑器结束安排：{{ words(c.plan_sources.editor_scene_card.ending_beat) }}</p><p>编辑器场景：{{ words(c.plan_sources.editor_scene_card.current_scene) }}</p><p>编辑器本章边界：{{ words(c.plan_sources.editor_scene_card.forbidden_progress) }}</p><template v-for="(node, index) in c.plan_sources.canvas_chapters" :key="index"><p>画布结束安排：{{ words(node.scene_consequence || node.ending_hook) }}</p><p>画布主要事件：{{ words(node.external_event) }}</p></template><p v-for="(scene, index) in c.plan_sources.canvas_scenes" :key="index">场景 {{ index + 1 }}：{{ words(scene.current_scene) }}；结束：{{ words(scene.ending_beat) }}；边界：{{ words(scene.forbidden_progress) }}</p></details>
            <details><summary>查看当前正文</summary><pre>{{ c.current_body }}</pre></details>
            <label>计划来源<select v-model="choices[c.chapter_id].plan_source"><option value="editor">编辑器</option><option value="canvas" :disabled="c.plan_sources.canvas_chapters.length !== 1">画布（保留全部关联场景）</option></select></label>
            <label class="workspace-check"><input v-model="choices[c.chapter_id].adopt_current" type="checkbox" :disabled="!c.body_characters" />将当前正文作为正式基线</label>
          </fieldset>
          <div class="workspace-actions"><button :disabled="busy || !!preview.issues.length || !!pendingDraft" @click="w.migrate">按所选内容迁移</button><button class="ghost" :disabled="busy" @click="preview = null">关闭预览</button></div>
        </section>

        <template v-if="project">
          <section v-if="chapter" class="chapter-guide" aria-label="本章创作进度">
            <nav aria-label="章节步骤"><button v-for="(step, index) in steps" :key="step.area" class="ghost" :aria-current="workflow.stage === index + 1 ? 'step' : undefined" @click="goTo(step.area)"><span>{{ index + 1 }}</span>{{ step.label }}</button></nav>
            <div class="chapter-next"><div><strong>{{ workflow.title }}</strong><p>{{ workflow.description }}</p></div><button class="ghost" @click="goTo(workflow.target)">{{ workflow.label }} ↓</button></div>
          </section>
          <details ref="settingsArea" tabindex="-1" class="workspace-section" :open="!project.chapters.length"><summary>作品资料 · {{ project.title }}{{ settingsDirty ? ' · 有未保存修改' : '' }}</summary>
            <fieldset :disabled="busy || !!pendingDraft || !!factDraft"><label>作品名称<input v-model="projectTitle" maxlength="120" /></label>
              <label>主要人物<textarea v-model="settings.protagonist" rows="2" maxlength="4000" /></label>
              <label>世界规则<textarea v-model="settings.worldview" rows="3" maxlength="8000" /></label>
              <label>故事方向<textarea v-model="settings.outline" rows="3" maxlength="12000" /></label>
              <label>作品风格<input v-model="settings.style" maxlength="4000" /></label>
              <label>默认章节字数<input v-model.number="settings.target_length" type="number" min="400" max="6000" /></label>
              <p class="save-status" role="status">{{ feedback.settingsStatus }}</p>
              <p v-if="operationArea === 'settings' && error" class="error" role="alert">{{ error }}</p>
              <p v-else-if="operationArea === 'settings' && notice && !settingsDirty" class="workspace-notice" role="status">{{ notice }}</p>
              <p v-if="settingsDirty && dirty" class="muted">可先保存作品资料；计划和正文中未保存的输入会保留。采用或生成前需核对最新资料。</p>
              <div class="workspace-actions"><button :disabled="!!feedback.saveSettings" aria-describedby="settings-save-reason" @click="w.saveSettings">{{ busy && operationArea === 'settings' ? '正在保存…' : '保存作品资料' }}</button><button class="ghost" :disabled="busy || !settingsDirty" @click="w.discardSettings">撤销资料修改</button></div>
              <p v-if="feedback.saveSettings" id="settings-save-reason" class="action-reason">保存资料：{{ feedback.saveSettings }}</p>
            </fieldset>
          </details>
          <section v-if="pendingDraft" ref="draftArea" tabindex="-1" class="workspace-section draft-choice" aria-label="草稿冲突">
            <h3>选择要继续编辑的草稿</h3><p>{{ pendingDraft.label }}</p>
            <div class="workspace-compare"><div><strong>项目保存内容</strong><p>{{ chapter?.candidate_plan?.content.goal || chapter?.selected_plan?.content.goal || '未填写目标' }}</p><pre>{{ chapter?.working_version?.body || '没有正文' }}</pre></div><div><strong>本机草稿</strong><p>{{ pendingDraft.draft.plan.goal }}</p><pre>{{ pendingDraft.draft.body || '没有正文' }}</pre></div></div>
            <div class="workspace-actions"><button @click="w.chooseDraft(true)">载入本机草稿</button><button class="ghost" @click="w.chooseDraft(false)">使用项目内容</button></div>
          </section>

          <template v-if="chapter">
            <section ref="planArea" tabindex="-1" class="workspace-section" aria-label="本章计划">
              <div class="workspace-section-head"><h3>本章计划</h3><span>{{ feedback.planStatus }}</span></div>
              <p v-if="chapter.plan_stale" class="error">前文或作品资料有变化。请核对计划，重新保存并采用。</p>
              <p v-if="chapter.selected_plan" class="muted">当前采用的创作意图：{{ chapter.selected_plan.content.goal }}</p>
              <fieldset :disabled="busy || !!pendingDraft || !!factDraft">
                <label>创作意图<textarea v-model="draft.plan.goal" rows="2" maxlength="4000" aria-describedby="goal-help" placeholder="例如：让读者感受到熟悉的城市突然变成丛林的震撼。" /></label>
                <p id="goal-help" class="muted">这一章为什么值得写？描述想呈现的情绪、认知或事件推进。</p>
                <template v-if="draft.plan.completion_mode !== 'conditions'">
                  <p class="muted">这份计划沿用原来的目标、结束状态和明确要求。整理后请核对条件，保存并采用才会生效。</p>
                  <label>结束状态（原计划）<textarea v-model="draft.plan.end_state" rows="2" maxlength="4000" /></label>
                  <button class="ghost" @click="convertPlan">整理为完成条件</button>
                </template>
                <h4>本章发生的变化（完成条件）</h4>
                <p class="muted">到章末，什么已经发生？写作与检查共用这些条件，人物的打算不等于事情已经完成。</p>
                <p v-if="!draft.plan.requirements.length" class="plan-empty">尚未添加完成条件。先写一条明确变化即可，不需要凑数量。</p>
                <fieldset v-for="(requirement, index) in draft.plan.requirements" :key="requirement.id">
                  <label>完成条件 {{ index + 1 }}<textarea v-model="requirement.text" rows="2" maxlength="4000" placeholder="例如：主角走出住处，发现街道被巨大的树木覆盖。" /></label>
                  <button class="ghost" @click="draft.plan.requirements.splice(index, 1)">移除条件 {{ index + 1 }}</button>
                </fieldset>
                <button class="ghost" :disabled="draft.plan.requirements.length >= 100" @click="addRequirement">添加完成条件</button>
                <label>本章不推进的内容（可选）<textarea v-model="boundaries" rows="2" aria-describedby="boundary-help" placeholder="例如：只写到看见丛林，尚未深入探索，也不揭示灾难的原因。每行一条。" /></label>
                <p id="boundary-help" class="muted">写清停止位置和留到后面的事情，仅约束本章。前章情况来自已采用正文，无须重复抄写。</p>
                <details :key="chapter.id + '-details'" class="plan-details"><summary>写作细节（可选）<small>{{ detailSummary || '主要经过、视角、写法与场景' }}</small></summary>
                  <p class="muted">需要时再补充，用来展开上面的完成条件。收起不会清除已填写的内容。</p>
                  <label>主要经过<textarea v-model="sequence" rows="3" placeholder="每行一个步骤，不必重复填写完成条件。" /></label>
                  <div class="workspace-two"><label>目标字数<input v-model.number="draft.plan.writing.target_length" type="number" min="400" max="6000" /></label><label>本章视角<input v-model="draft.plan.writing.pov" /></label></div>
                  <label>写法要求<textarea v-model="draft.plan.writing.style" rows="2" /></label>
                  <fieldset v-for="(scene, index) in draft.plan.scenes" :key="scene.id"><legend>场景 {{ index + 1 }}</legend>
                    <label>地点<input v-model="scene.location" /></label><label>场景视角<input v-model="scene.pov" /></label><label>参与人物<input :value="scene.participants.join('、')" @input="participants(index, $event)" placeholder="用顿号分隔" /></label>
                    <label>场景目的<textarea v-model="scene.purpose" rows="2" /></label><label>场景结束变化<textarea v-model="scene.end_state" rows="2" /></label><button class="ghost" @click="draft.plan.scenes.splice(index, 1)">移除此场景</button>
                  </fieldset><button class="ghost" :disabled="draft.plan.scenes.length >= 100" @click="addScene">添加场景</button>
                </details>
                <p class="save-status" role="status">{{ feedback.planStatus }}{{ feedback.missing.length ? ' 还需' + feedback.missing.join('；') + '，暂不能采用；仍可保存草稿。' : '' }}</p>
                <p v-if="operationArea === 'plan' && error" class="error" role="alert">{{ error }}</p>
                <p v-else-if="operationArea === 'plan' && notice && !planDirty" class="workspace-notice" role="status">{{ notice }}</p>
                <p v-if="settingsDirty" class="muted">保存计划不会保存或丢弃作品资料修改。资料保存后，请核对计划并重新保存，再采用。</p>
                <div class="workspace-actions"><button :disabled="!!feedback.savePlan" aria-describedby="plan-save-reason" @click="w.savePlan">{{ busy && operationArea === 'plan' ? '正在处理…' : '保存计划' }}</button><button :disabled="!!feedback.selectPlan" aria-describedby="plan-select-reason" @click="w.selectPlan">采用此计划</button></div>
                <p v-if="feedback.savePlan" id="plan-save-reason" class="action-reason">保存计划：{{ feedback.savePlan }}</p>
                <p v-if="feedback.selectPlan" id="plan-select-reason" class="action-reason">采用计划：{{ feedback.selectPlan }}</p>
              </fieldset>
            </section>

            <section ref="writingArea" tabindex="-1" class="workspace-section" aria-label="正文编辑">
              <div class="workspace-section-head"><h3>正文草稿</h3><span>{{ draft.body.length }} 字 · {{ textDirty ? '有未保存修改' : chapter.working_version_id ? '已保存' : '尚未保存' }}</span></div>
              <p v-if="chapter.accepted_version_id" class="muted">已有正式采用版本。修改此草稿不会覆盖它。</p>
              <p v-if="chapter.dependency_status === 'stale'" class="error">正式正文的前文依据待复核。原文保留，请核对后保存新草稿再采用。</p>
              <p class="muted">可以生成本章草稿，也可以直接手写。生成结果不会自动覆盖当前输入。</p>
              <div class="workspace-actions"><button :disabled="!!feedback.generate" aria-describedby="generate-reason" @click="w.model.startTask('generate')">生成正文草稿</button></div>
              <p v-if="feedback.generate" id="generate-reason" class="action-reason">生成正文：{{ feedback.generate }}</p>
              <p v-if="hasNewText" class="workspace-notice">模型已保存正文结果。<button :disabled="!!feedback.load" aria-describedby="load-reason" @click="w.loadModelResult">载入最新草稿</button> 也可以在历史版本中查看。<span v-if="feedback.load" id="load-reason">{{ feedback.load }}</span></p>
              <fieldset :disabled="busy || !!pendingDraft || !!factDraft"><label>章节标题<input v-model="draft.title" maxlength="120" /></label><label>正文<textarea v-model="draft.body" class="workspace-prose" rows="16" maxlength="20000" placeholder="从这里开始写这一章。" /></label>
                <p class="save-status" role="status">{{ feedback.textStatus }}</p>
                <p v-if="operationArea === 'text' && error" class="error" role="alert">{{ error }}</p>
                <p v-else-if="operationArea === 'text' && notice && !textDirty" class="workspace-notice" role="status">{{ notice }}</p>
                <p v-if="settingsDirty" class="muted">可先保存正文草稿，作品资料修改会保留；资料保存后请核对并重新保存正文，再采用。</p>
                <div class="workspace-actions"><button :disabled="!!feedback.saveText" aria-describedby="text-save-reason" @click="w.saveText">{{ busy && operationArea === 'text' ? '正在处理…' : '保存正文草稿' }}</button><button class="ghost" @click="goTo('review')">去检查与修改 ↓</button><button class="ghost" @click="w.exportInput">导出当前输入</button></div>
                <p v-if="feedback.saveText" id="text-save-reason" class="action-reason">保存正文：{{ feedback.saveText }}</p>
              </fieldset>
              <details v-if="chapter.accepted_version"><summary>查看正式采用正文</summary><pre class="workspace-prose-preview">{{ chapter.accepted_version.body }}</pre></details>
            </section>
            <section ref="reviewArea" tabindex="-1" class="workspace-section" aria-label="检查与修改">
              <h3>检查与修改</h3>
              <p class="muted">检查针对已保存的正文。可以按建议修改，也可以自行阅读后决定采用。</p>
              <div class="workspace-actions"><button :disabled="!!feedback.review" aria-describedby="review-reason" @click="w.model.startTask('review')">检查已保存正文</button><button class="ghost" @click="goTo('confirm')">去确认正文 ↓</button></div>
              <p v-if="feedback.review" id="review-reason" class="action-reason">检查正文：{{ feedback.review }}</p>
              <template v-if="currentReview"><p>模型检查结论：{{ verdicts[currentReview.content.status] }}{{ dirty ? '（仅针对已保存内容）' : '' }}</p>
                <p v-if="reviewProblems.length" class="save-status">有 {{ reviewProblems.length }} 项需要核对，先处理下面的问题。</p>
                <article v-for="item in reviewProblems" :key="item.id" class="workspace-version"><strong>{{ verdicts[item.verdict] }} · {{ reviewLabel(item.id) }}</strong><p>{{ item.explanation }}</p><blockquote v-for="quote in item.evidence" :key="quote">{{ quote }}</blockquote><p v-if="item.suggestion">修改建议：{{ item.suggestion }}</p></article>
                <details v-if="reviewPassed.length" :key="currentReview.id"><summary>已通过的检查项（{{ reviewPassed.length }}）</summary><article v-for="item in reviewPassed" :key="item.id" class="workspace-version"><strong>{{ reviewLabel(item.id) }}</strong><p>{{ item.explanation }}</p><blockquote v-for="quote in item.evidence" :key="quote">{{ quote }}</blockquote><p v-if="item.suggestion">修改建议：{{ item.suggestion }}</p></article></details>
                <details><summary>检查范围与限制</summary><p class="muted">核对完成条件、设定、线索、本章边界及有来源的作者意见。暂无法判断不代表通过；视角、字数和场景细节尚无独立完整检查，模型也可能漏判。</p></details>
                <label>补充修改意见（可选）<textarea v-model="instruction" rows="2" maxlength="4000" /></label>
                <button :disabled="!!feedback.revise" aria-describedby="revise-reason" @click="w.model.startTask('revise')">按意见修改一次</button><p v-if="feedback.revise" id="revise-reason" class="action-reason">修改正文：{{ feedback.revise }}</p><p class="muted">修改后形成新草稿，需要重新检查。作者也可以保留检查结论，直接采用已保存正文。</p>
              </template>
              <p v-else class="muted">{{ reviewTask && ['failed','interrupted','cancelled','superseded'].includes(reviewTask.status) ? '本次检查未得到可用结论，不能视为通过。可单独重新检查。' : reviewTask && ['queued','running'].includes(reviewTask.status) ? '正在检查已保存正文…' : '当前正文尚无有效检查报告。正文、计划或前文变化后需要重新检查。' }}</p>
            </section>
            <section ref="confirmArea" tabindex="-1" class="workspace-section" aria-label="确认正文">
              <h3>确认用于后续章节</h3>
              <p class="muted">采用已保存的正文后，后续章节才会使用它。未保存的修改不计入；不要求模型检查必须通过。</p>
              <p v-if="chapter.accepted_version_id && chapter.accepted_version_id === chapter.working_version_id && chapter.dependency_status === 'current'" class="save-status">已采用这份保存版本。{{ textDirty ? '当前编辑框还有未保存的修改。' : '可以从章节列表继续下一章。' }}</p>
              <details v-if="chapter.working_version"><summary>核对将要采用的已保存正文</summary><pre>{{ chapter.working_version.body || '尚无正文内容' }}</pre></details>
              <div class="workspace-actions"><button :disabled="!!feedback.adopt" aria-describedby="text-adopt-reason" @click="w.adopt">采用当前正文</button><button class="ghost" @click="goTo('writing')">返回正文编辑</button></div>
              <p v-if="feedback.adopt" id="text-adopt-reason" class="action-reason">采用正文：{{ feedback.adopt }}</p>
              <p v-if="operationArea === 'text' && error" class="error" role="alert">{{ error }}</p>
              <p v-if="chapter.acceptance_id" class="muted">事实整理是可选辅助，未确认事实时仍可根据已采用正文继续写作。</p>
            </section>
            <section v-if="chapter.acceptance_id" ref="factsArea" tabindex="-1" class="workspace-section" aria-label="故事事实">
              <h3>故事事实</h3><p class="muted">模型提取后先作为候选，核对确认后才用于后续章节。未确认时仍可根据完整采用正文继续写作。人物猜测和打算不等同于已发生事件。</p>
              <template v-if="currentFacts && !factDraft"><p><strong>{{ currentFacts.confirmation_status === 'confirmed' ? '已由作者确认' : '待作者核对，尚未进入后续上下文' }}</strong></p><p v-if="!currentFacts.content.facts.length">当前没有事实条目，不代表本章没有发生事情。</p><article v-for="(fact, index) in currentFacts.content.facts" :key="index" class="workspace-version"><strong>{{ factKinds[fact.category] }}{{ fact.subject ? ` · ${fact.subject}` : '' }}</strong><p>{{ fact.statement }}</p><details><summary>查看原文证据（{{ evidenceSpans(fact).length }} 段）</summary><blockquote v-for="(span, sourceIndex) in evidenceSpans(fact)" :key="sourceIndex">{{ span.text }}</blockquote></details></article></template>
              <button v-if="!factDraft" class="ghost" :disabled="!!feedback.facts" aria-describedby="facts-reason" @click="w.editFacts">{{ currentFacts?.confirmation_status === 'confirmed' ? '修正或补录事实' : currentFacts ? '核对候选事实' : '手工补录事实' }}</button>
              <p v-if="!factDraft && feedback.facts" id="facts-reason" class="action-reason">整理事实：{{ feedback.facts }}</p>
              <button v-if="currentFacts && !factDraft" class="ghost" @click="w.exportFacts">导出事实与证据</button>
              <FactEditor v-if="factDraft" :facts="factDraft" :body="chapter.accepted_version?.body || ''" :disabled="busy"
                :can-save="!dirty && !settingsDirty && !pendingDraft" @update:facts="factDraft = $event" @save="w.saveFacts" @cancel="factDraft = null" />
              <template v-if="!currentFacts && !factDraft"><p>当前采用正文尚无有效事实快照。采用正文已保留；下一章在容量允许时直接读取前文正文。</p><button :disabled="!!feedback.facts" aria-describedby="facts-reason" @click="w.model.startTask('facts')">整理或重试本章事实</button></template>
            </section>
            <details ref="tasksArea" tabindex="-1" class="workspace-section" aria-label="模型任务" :open="w.model.active.value || !!taskError || !!activity.tasks[0]?.error.message"><summary>任务与执行记录（{{ activity.tasks.length }}）{{ w.model.active.value ? ' · 正在执行' : '' }}</summary><p v-if="taskError" class="error" role="alert">{{ taskError }}</p><p v-if="!activity.tasks.length" class="muted">尚未执行模型任务。</p>
              <article v-for="task in activity.tasks" :key="task.id" class="workspace-version"><strong>{{ taskNames[task.kind] || task.kind }} · {{ taskStatuses[task.status] || task.status }}</strong><p v-if="task.error.message" class="error">{{ task.error.message }}</p><button v-if="['queued','running'].includes(task.status)" class="ghost" @click="w.model.cancelTask(task.id)">取消任务</button><details v-if="task.events.length"><summary>执行记录</summary><p v-for="(event, index) in task.events" :key="index">{{ new Date(event.at).toLocaleTimeString('zh-CN') }} · {{ event.step }}</p></details>
                <details v-if="task.context_sources"><summary>本次任务使用的前文</summary><p v-if="!task.context_sources.length">本次任务没有前章。</p><p v-for="source in task.context_sources" :key="source.version_id">第 {{ source.chapter_order }} 章 · {{ source.title }}：{{ source.has_body ? `完整采用正文（${source.body_characters} 字符）` : '旧任务仅使用摘要，未包含完整正文' }}{{ source.has_facts ? `；辅助摘要 ${source.fact_count} 条` : source.facts_omitted_reason === 'capacity' ? '；容量不足，省略辅助摘要，保留原文' : '；无辅助摘要' }}</p><p class="muted">记录任务建立时的输入，可能与当前版本不同。</p></details>
                <details v-if="task.result.incomplete_body"><summary>查看未完成输出（未作为正文保存）</summary><pre>{{ task.result.incomplete_body }}</pre></details></article>
              <details v-if="activity.reviews.some(r => r.stale) || activity.facts.some(f => f.stale)"><summary>过期报告与事实</summary><p class="muted">保留作对照，不进入当前可信上下文。</p><pre v-for="r in activity.reviews.filter(r => r.stale)" :key="r.id">{{ r.content }}</pre><pre v-for="f in activity.facts.filter(f => f.stale)" :key="f.id">{{ f.content }}</pre></details>
            </details>
            <details class="workspace-section"><summary>历史版本（{{ history.versions.length }}）</summary><p v-if="feedback.restore" id="restore-reason" class="action-reason">恢复历史：{{ feedback.restore }}</p><p class="muted">恢复先形成工作草稿。请先保存当前修改，再恢复其他版本。</p>
              <article v-for="(version, index) in [...history.versions].reverse()" :key="version.id" class="workspace-version"><strong>{{ version.title }} · {{ version.body.length }} 字</strong><small>{{ localTime(version.created_at) }} · {{ version.id === chapter.accepted_version_id ? '采用版本' : `历史 ${history.versions.length - index}` }}</small><details><summary>预览正文</summary><pre>{{ version.body }}</pre></details><div class="workspace-actions"><button class="ghost" :disabled="!!feedback.restore" aria-describedby="restore-reason" @click="w.restore(version.id, false)">恢复正文为草稿</button><button v-if="version.plan_id" class="ghost" :disabled="!!feedback.restore" aria-describedby="restore-reason" @click="w.restore(version.id, true)">同时取回当时计划</button></div></article>
            </details>
          </template>
          <p v-else class="workspace-empty">作品已建立。在左侧新增第一章，再填写章节目标或直接开始写作。</p>
        </template>
        <div v-else-if="!preview" class="workspace-empty"><h3>给故事一个独立的地方</h3><p>新建作品即可开始，无需先聊天。也可以预览并迁移已有作品。</p></div>
      </main>
    </div>
  </section>
</template>

<style scoped>
.chapter-guide{padding:0 0 20px}.chapter-guide nav{display:flex;gap:8px;border-bottom:1px solid #ffffff20}.chapter-guide nav button{display:flex;align-items:center;gap:8px;border:0;border-radius:0;padding:12px 10px;color:#b8b6aa}.chapter-guide nav button[aria-current="step"]{color:#ead797;box-shadow:inset 0 -2px #d6bd79}.chapter-guide nav button span{font-size:12px;opacity:.7}.chapter-next{display:flex;align-items:center;justify-content:space-between;gap:20px;padding-top:18px}.chapter-next strong{font-size:16px}.chapter-next p{margin:7px 0 0;color:#b8b6aa;font-size:13px;line-height:1.7}.chapter-next button{flex-shrink:0}.plan-details summary{display:flex;align-items:baseline;flex-wrap:wrap;gap:10px}.plan-details summary::before{content:'▸';font-size:12px}.plan-details[open] summary::before{content:'▾'}.plan-details summary small{font-size:12px;font-weight:normal;color:#b8b6aa}.plan-empty{color:#c8c5ba;font-size:13px;border-left:2px solid #d6bd79;padding-left:12px;line-height:1.8}.workspace-section{scroll-margin-top:20px}.workspace-section:focus-visible{outline:1px solid #d6bd79;outline-offset:5px}.chapter-guide button{transition:color .15s,background-color .15s}.chapter-guide button:hover{background:#ffffff08}
@media(max-width:760px){.chapter-guide nav{flex-wrap:wrap;gap:0}.chapter-guide nav button{flex:1 1 45%;justify-content:center}.chapter-next{align-items:flex-start;flex-direction:column;gap:12px}}
@media(prefers-reduced-motion:reduce){.chapter-guide button{transition:none}}
.save-status{font-size:14px;line-height:1.7;color:#e7d59e;margin:14px 0 6px}.action-reason{font-size:13px;line-height:1.7;color:#c8c5ba;margin:6px 0}
.workspace-panel{min-width:0;padding:26px;overflow:auto;flex:1;grid-column:2/-1}.workspace-header,.workspace-section-head{display:flex;align-items:center;justify-content:space-between;gap:16px}.workspace-header{margin-bottom:22px}.workspace-header h2{margin:0 0 8px}.workspace-layout{display:grid;grid-template-columns:220px minmax(0,1fr);gap:28px}.workspace-rail{border-right:1px solid #ffffff20;padding-right:20px}.workspace-rail h3{margin:20px 0 12px}.workspace-rail nav{display:grid;gap:6px;margin-top:14px}.workspace-rail nav button{text-align:left;display:grid;gap:4px}.workspace-rail button.active{border-color:#c4b775;background:#c4b77525}.workspace-main{max-width:1000px;min-width:0}.workspace-section{border-top:1px solid #ffffff25;padding:22px 0}.workspace-section-head h3{margin:0}.workspace-section-head span,.workspace-version small{font-size:12px;opacity:.65}.workspace-section fieldset{border:0;padding:0;margin:14px 0}.workspace-section fieldset fieldset{border-left:2px solid #c4b77560;padding-left:16px}.workspace-panel label{display:grid;gap:7px;margin:12px 0;font-size:13px}.workspace-panel input,.workspace-panel textarea,.workspace-panel select{box-sizing:border-box;width:100%;font:inherit;color:inherit;background:#ffffff07;border:1px solid #ffffff25;border-radius:7px;padding:10px}.workspace-panel textarea{resize:vertical;line-height:1.7}.workspace-panel button{cursor:pointer;border-radius:7px;padding:9px 12px}.workspace-panel button:disabled{opacity:.4;cursor:default}.workspace-panel details{margin:16px 0}.workspace-panel summary{cursor:pointer;font-weight:600}.workspace-actions{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}.workspace-two,.workspace-compare{display:grid;grid-template-columns:1fr 1fr;gap:16px}.workspace-prose{min-height:360px;font-size:16px!important;line-height:1.9!important}.workspace-panel pre{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.8;max-height:350px;overflow:auto}.workspace-version{padding:16px 0;border-bottom:1px solid #ffffff15}.workspace-version small{display:block;margin-top:6px}.workspace-notice{padding:12px;border-left:3px solid #a8b89b;background:#a8b89b12}.workspace-empty{padding:70px 20px;line-height:1.9;color:#b8b6aa}.workspace-check{display:flex!important;align-items:center}.workspace-check input{width:auto}.draft-choice{border-left:3px solid #c4b775;padding-left:16px}.workspace-panel .muted{font-size:13px;line-height:1.7;opacity:.65}
.workspace-panel button{border:1px solid #d6bd79;background:#d6bd79;color:#1c2118;font:inherit;font-size:13px}.workspace-panel button.ghost,.workspace-rail nav button,.workspace-rail details button{background:transparent;border-color:#ffffff30;color:#e7e4d8}.workspace-rail nav button.active{border-color:#c4b775;background:#c4b77525}.workspace-panel button:focus-visible,.workspace-panel summary:focus-visible{outline:2px solid #ead797;outline-offset:3px}
@media(max-width:900px){.workspace-layout{grid-template-columns:1fr}.workspace-rail{border-right:0;border-bottom:1px solid #ffffff20;padding:0 0 16px}.workspace-rail nav{display:flex;flex-wrap:wrap}.workspace-header{align-items:flex-start}.workspace-panel{padding:18px}.workspace-two,.workspace-compare{grid-template-columns:1fr}}
/* The app shell becomes one column at the same breakpoint. */
@media(max-width:760px){.workspace-panel{grid-column:auto}}
</style>
