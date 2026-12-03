import { computed } from 'vue';
import { planReady } from './plan';
import type { useWorkspace } from './useWorkspace';

export type ChapterArea = 'plan' | 'writing' | 'review' | 'confirm' | 'settings' | 'draft' | 'facts' | 'tasks';
// Navigation advice only: never saves, adopts, generates or changes the draft.
export function useChapterWorkflow(w: ReturnType<typeof useWorkspace>) {
  return computed(() => {
    const hint = (stage: number, target: ChapterArea, title: string, description: string, label: string) =>
      ({ stage, target, title, description, label });
    const c = w.chapter.value;
    if (w.pendingDraft.value) return hint(1, 'draft', '先核对草稿差异', '选择继续编辑的内容后，再进行保存或写作。', '核对草稿');
    if (w.factDraft.value) return hint(4, 'facts', '正在核对故事事实', '确认或取消本次事实编辑后，可以继续修改章节。', '返回事实编辑');
    if (w.model.active.value || w.model.submitting.value) {
      const task = w.model.activity.value.tasks.find(t => ['queued', 'running'].includes(t.status) && t.kind !== 'extract_facts');
      return hint(task?.kind === 'review' || task?.kind === 'revise' ? 3 : 2, 'tasks', '本章任务正在处理', '可以继续编辑；任务结果不会自动覆盖当前输入。', '查看任务进度');
    }
    if (w.model.hasNewText.value) return hint(2, 'writing', '新正文已生成，尚未载入', '先查看新稿提示。若当前输入有修改，请先保留输入，再核对新版本。', '查看新稿提示');
    if (w.settingsDirty.value) return hint(1, 'settings', '作品资料有修改', '先保存或撤销资料修改；章节输入会保留。', '处理作品资料');
    const prior = w.project.value?.chapters.find(ch => c && ch.chapter_order < c.chapter_order && (!ch.acceptance_id || ch.dependency_status === 'stale'));
    if (prior) return hint(1, 'plan', `先处理第 ${prior.chapter_order} 章的承接依据`, '可以先保存本章草稿。生成或采用前，请从章节列表核对并采用前章正文。', '查看本章计划');
    if (w.planDirty.value || c?.candidate_plan_stale || c?.plan_stale) return hint(1, 'plan', '章节计划需要核对', '核对并保存计划，再确认采用；正文输入仍会保留。', '核对本章计划');
    if (w.textDirty.value || c?.working_version_stale) return hint(2, 'writing', '正文有修改或依据变化', '核对后保存正文草稿，再检查或采用。', '返回正文编辑');
    if (c?.accepted_version_id && c.accepted_version_id === c.working_version_id && c.dependency_status === 'current' && c.candidate_plan_id === c.selected_plan_id) {
      return hint(4, 'confirm', '当前正文已采用', '后续章节将使用这份正文。事实核对是可选辅助，不必等待它才能继续写作。', '查看采用结果');
    }
    const hasBody = !!c?.working_version?.body.trim();
    // Handwritten prose may be adopted without a plan; preserve that existing route.
    if (!c?.selected_plan_id && !c?.candidate_plan_id && hasBody) return hint(3, 'confirm', '手写正文已保存', '可以阅读后直接采用；若希望模型检查，请先填写并采用章节计划。', '核对并采用正文');
    if (!c?.candidate_plan_id || !planReady(w.draft.value.plan)) return hint(1, 'plan', '先明确这一章的变化', '填写创作意图与完成条件；不完整的计划也可以先保存。', '填写本章计划');
    if (c.candidate_plan_id !== c.selected_plan_id) return hint(1, 'plan', '计划已保存，等待采用', '确认这份计划用于本章写作后，再生成正文。', '确认本章计划');
    if (!hasBody) return hint(2, 'writing', '计划已采用，可以开始写作', '可以生成正文草稿，也可以直接手写；保存不会自动采用。', '开始写作');
    const review = w.model.currentReview.value;
    if (!review) return hint(3, 'review', '正文已保存，等待核对', '可检查正文或自行阅读确认。检查不是强制采用门槛。', '检查与修改');
    if (review.content.status !== 'passed') return hint(3, 'review', '检查中仍有待处理项', '先查看需要修改或无法判断的项目，再决定修改或保留。', '查看检查问题');
    return hint(4, 'confirm', '检查通过，等待作者确认', '模型检查不代替作者判断。采用后，这份正文才进入后续章节。', '核对并采用正文');
  });
}
