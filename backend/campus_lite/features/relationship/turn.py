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
                change = dict(kind=category, type=item.get('event_type', item.get('memory_type')),
                              operation=item.get('operation'), evidence=evidence)
                if category == 'memory':
                    change['subject'] = item.get('subject', 'unknown')
                changes.append(change)
        return (
            '本轮用户表达的语义理解（不代表操作已经执行）：\n'
            + json.dumps(changes, ensure_ascii=False)
            + '\n以本轮原话为准；旧关系档案是本轮之前的状态。repair 表示用户接受已发生的调整，'
            '不能继续说用户尚未接受，也不代表所有伤害已消除或关系已恢复。'
            'complete 是用户报告完成，不能把请求、拟执行动作或助手建议说成已经完成。'
            '旧 open_thread 是待办，不代表当前兴趣；偏好变化不自动取消旧任务。'
            'subject=roleplay 只属于扮演身份，不是现实用户事实；unknown 不得当作已确认事实。'
        )
