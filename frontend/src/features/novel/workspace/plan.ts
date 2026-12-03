import { clone, type Plan } from "./types";

export function planReady(plan: Plan) {
  return planMissing(plan).length === 0;
}

export function planMissing(plan: Plan): string[] {
  const missing: string[] = [];
  if (!plan.goal.trim()) missing.push("填写创作意图");
  if (plan.completion_mode === "conditions" && !plan.requirements.length) missing.push("补充至少一条完成条件");
  const blank = plan.requirements.flatMap((r, i) => r.text.trim() ? [] : [i + 1]);
  if (blank.length) missing.push(`填写或移除空白的完成条件（第 ${blank.join('、')} 条）`);
  if (plan.completion_mode === "conditions" ? !!plan.end_state : !plan.end_state.trim()) {
    missing.push(plan.completion_mode === "conditions" ? "将原结束状态整理到完成条件中" : "填写原计划的结束状态");
  }
  return missing;
}

// Explicit user action only. Preserve whole legacy statements for author review;
// punctuation is not a reliable way to infer separate semantic requirements.
export function asConditions(plan: Plan): Plan {
  const next = clone(plan);
  if (next.completion_mode === "conditions") return next;
  for (const text of [plan.goal, plan.end_state]) {
    if (text.trim() && !next.requirements.some(r => r.text.trim() === text.trim())) {
      next.requirements.push({ id: crypto.randomUUID(), text });
    }
  }
  if (next.requirements.length > 100) throw new Error("整理后超过 100 条，请先合并重复要求；原计划已保留。");
  next.completion_mode = "conditions";
  next.end_state = "";
  return next;
}
