"""A source-bound, pre-reply interpretation reused by the write side."""
from dataclasses import dataclass
import json

from ...llm_parts.results import ModelResult


@dataclass(frozen=True)
class PreparedTurn:
    session_id: str
    source_id: str
    user_text: str
    memory_context: dict
    memory: ModelResult
    state: ModelResult
    bond: ModelResult

    def response_context(self) -> str:
        # Expose evidence and operation kinds, never scores or unverified paraphrases.
        changes = []
        for result, category in ((self.memory, 'memory'), (self.bond, 'relationship')):
            if result.error:
                continue
            for item in result.value or []:
                if category == 'relationship' and (
                    item.get('stance') != 'assertion' or item.get('target') != 'current_relationship'
                    or item.get('boundary_fit') != 'consistent' or item.get('evidence_grade') not in {'explicit', 'strong'}
                ):
                    continue
                evidence = item.get('evidence_text', '')
                if not evidence or evidence not in self.user_text:
                    continue
                changes.append(dict(kind=category, type=item.get('event_type', item.get('memory_type')),
                                    operation=item.get('operation'), evidence=evidence))
        return (
            '本轮用户表达的结构化判断（待校验和写入，不是保存回执）：\n'
            + json.dumps(changes, ensure_ascii=False)
            + '\n以本轮原话为准；旧关系档案是本轮之前的状态。repair 表示用户接受已发生的调整，'
            '不能继续说用户尚未接受，也不代表所有伤害已消除或关系已恢复。'
            'complete 是用户报告完成，不能把请求、拟执行动作或助手建议说成已经完成。'
            '旧 open_thread 是待办，不代表当前兴趣；偏好变化不自动取消旧任务。'
            '不要把本轮待处理的变更说成已保存、任务已关闭或分数已更新；此前已保存的完成或撤销状态可以如实说明。'
        )
