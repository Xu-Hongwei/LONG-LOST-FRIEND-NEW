import { computed } from 'vue';
import { planMissing } from './plan';
import type { useWorkspace } from './useWorkspace';

// Every action uses the same reason for its disabled state and visible explanation.
export function useWorkspaceFeedback(w: ReturnType<typeof useWorkspace>) {
  return computed(() => {
    const c = w.chapter.value;
    const common = w.busy.value ? '正在处理，请稍候。'
      : w.pendingDraft.value ? '请先在上方选择要继续编辑的草稿。'
      : w.factDraft.value ? '请先确认保存或取消事实编辑。' : '';
    const settingsPending = w.settingsDirty.value ? '请先保存或撤销作品资料修改。' : '';
    const chapterPending = w.dirty.value ? '请先保存章节中修改的计划或正文。' : '';
    const prior = w.project.value?.chapters.find(ch => c && ch.chapter_order < c.chapter_order &&
      (!ch.acceptance_id || ch.dependency_status === 'stale'));
    const priorReason = prior ? `请先${prior.acceptance_id ? '复核并重新采用' : '采用'}第 ${prior.chapter_order} 章正文。` : '';
    const missing = planMissing(w.draft.value.plan);
    const planStatus = w.planDirty.value ? '计划有修改，尚未保存。'
      : !c?.candidate_plan_id ? '计划尚未保存。'
      : c.candidate_plan_stale ? '计划草稿已保存，但依据已变化，需核对后重新保存。'
      : c.selected_plan_id === c.candidate_plan_id && !c.plan_stale ? '计划已保存并采用。' : '计划草稿已保存。';
    const selectPlan = common || settingsPending || (w.planDirty.value || !c?.candidate_plan_id ? '请先保存当前计划。' : '') ||
      (missing.length ? `采用前请${missing.join('；')}。` : '') ||
      (c?.candidate_plan_stale ? '计划依据已变化，请核对后重新保存计划。' : '') ||
      (c?.candidate_plan_id === c?.selected_plan_id && c?.plan_stale ? '计划依据已变化，请核对后重新保存计划。' : '') ||
      (c?.selected_plan_id && c.selected_plan_id === c.candidate_plan_id ? '当前计划已采用，无需重复采用。' : '');
    const model = common || (w.model.submitting.value ? '正在提交任务，请稍候。' : '') || settingsPending || chapterPending ||
      (w.model.active.value ? '本章还有任务正在执行，请等待完成或取消任务。' : '');
    const planForModel = !c?.selected_plan_id ? '请先保存并采用章节计划。'
      : c.plan_stale ? '计划依据已变化，请核对后重新保存并采用。'
      : c.candidate_plan_id !== c.selected_plan_id ? '当前候选计划尚未采用，请先采用此计划。' : '';
    const generate = model || priorReason || planForModel;
    const review = generate || (!c?.working_version?.body.trim() ? '请先保存有内容的正文草稿。' : '') ||
      (c?.working_version_stale ? '正文依据已变化，请核对后重新保存正文草稿。' : '');
    return {
      planStatus, missing,
      settingsStatus: w.settingsDirty.value ? '作品资料有修改，尚未保存。' : '作品资料已保存。',
      textStatus: w.textDirty.value ? '正文草稿有修改，尚未保存。' : c?.working_version_stale ? '正文草稿已保存，但依据已变化，需核对后重新保存。' : c?.working_version_id ? '正文草稿已保存。' : '正文草稿尚未保存。',
      saveSettings: common || (!w.projectTitle.value.trim() ? '请填写作品名称。' : '') || (!w.settingsDirty.value ? '作品资料没有未保存的修改。' : ''),
      savePlan: common,
      selectPlan,
      saveText: common || (!w.draft.value.title.trim() ? '请填写章节标题。' : ''),
      adopt: common || settingsPending || chapterPending || priorReason ||
        (!c?.working_version?.body.trim() ? '请先保存有内容的正文草稿。' : '') ||
        (c?.plan_stale ? '计划依据已变化，请核对后重新保存并采用计划。' : '') ||
        (c?.working_version_stale ? '正文依据已变化，请核对后重新保存正文草稿。' : '') ||
        (c?.working_version_id === c?.accepted_version_id && c?.dependency_status === 'current' ? '当前正文已采用，无需重复采用。' : ''),
      generate, review,
      revise: review || (!w.model.currentReview.value ? '请先检查当前已保存正文。' : ''),
      load: common || settingsPending || chapterPending,
      facts: model || (c?.dependency_status === 'stale' ? '前文依据已变化，请先复核并重新采用本章正文。' : ''),
      restore: common || settingsPending || chapterPending,
    };
  });
}
