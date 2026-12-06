"""Explicit task participation; private memories are never searched for siblings."""
import json
import re

from .memory_policy import MemoryConflict, effective_status
from .memory_retrieval import MemoryRanker


class MemoryTasks:
    def __init__(self, storage):
        self.storage = storage

    def candidates(self, owner):
        # Names alone are not authority: writer checks the live accessible card again.
        return [{'id': card['id'], 'name': card['name']}
                for card in self.storage.list_character_cards(owner)]

    def participants(self, memory_id):
        with self.storage.connect() as conn:
            return [dict(row) for row in conn.execute('''SELECT c.id, c.name FROM characters c
                JOIN memory_task_participants p ON p.character_id=c.id
                WHERE p.memory_id=? AND c.deleted_at='' ORDER BY c.id''', (memory_id,))]

    def context(self, session_id, query):
        session = self.storage.get_session(session_id)
        if not session:
            return ''
        ranker = MemoryRanker(query)
        explicit = bool(re.search(r'任务|待办|事项|未完成|没做|完成|取消|进度|处理|做完|寄出', query))
        tasks = [row for row in self.storage.list_memories(session['visitor_id'], session['character_id'], session_id)
                 if row['memory_type'] == 'open_thread']
        access = ''
        if re.search(r'共享|同步', query):
            shared_count = sum(bool(json.loads(row['task_participants_json'])) for row in tasks)
            access = (f'当前可访问的共享任务总数：{shared_count}（包括已结束任务）。'
                      '聊天里过去提到过，不代表当前仍有共享访问权限；清单中没有的任务只能说过去聊过，不能说仍能查看其共享记录。\n')
        rows = [row for row in tasks if explicit or ranker.keyword_score(row['content']) >= .25]
        rows.sort(key=lambda row: (ranker.keyword_score(row['content']), row['updated_at'], row['revision']), reverse=True)
        if not rows:
            return access + ('本次可见记录中未找到相关待办；不能据此断言从未约定，也不能关闭其他角色的私人任务。' if explicit else '')
        labels = {'active': '未完成', 'completed': '已完成', 'retracted': '已取消', 'expired': '已过期，不能推断完成'}
        subjects = {'user': '现实用户待办', 'roleplay': '扮演身份，不是现实用户待办',
                    'unknown': '主体未确认，不能当作现实用户待办'}
        lines = ['已保存的任务状态（优先于旧对话或原说明中的“尚未做”；不含本轮待处理变更）：']
        for row in rows[:6]:
            participants = json.loads(row['task_participants_json'])
            scope = '共享：' + '、'.join(card['name'] for card in participants) if participants else '仅当前记录范围，未共享'
            status = labels[effective_status(row['status'], row['expires_at'])]
            subject = subjects.get(row['subject'], subjects['unknown'])
            lines.append(f"- [{status}；{scope}；{subject}] 原任务说明：" + json.dumps(row['content'], ensure_ascii=False))
        lines.append('仅列出最多六条相关记录；已经完成或取消的任务不属于待办，不要因原说明仍写“未做”而重新打开。')
        return access + '\n'.join(lines)

    def validate(self, item, context, owner, evidence, source_text):
        evidence = item.get('sharing_evidence_text') or evidence
        if not isinstance(evidence, str) or not evidence or evidence not in source_text:
            return None, 'ungrounded_task_sharing'
        ids = item.get('share_with_character_ids')
        if not isinstance(ids, list) or not 1 <= len(ids) <= 8 or any(not isinstance(cid, str) for cid in ids):
            return None, 'invalid_task_participants'
        candidates = {card['id']: card for card in context.get('share_candidates', [])}
        for cid in ids:
            card = candidates.get(cid)
            live = self.storage.get_character_card(cid, owner)
            if not card or not live or live['name'] != card['name'] or card['name'] not in evidence:
                return None, 'unconfirmed_task_participant'
            if sum(other['name'] == card['name'] for other in candidates.values()) != 1:
                return None, 'ambiguous_task_participant'
        return sorted(set(ids)), None

    def change_participants(self, target, owner, character_id, session_id, source_id, evidence, ids, *, remove=False):
        if (target['memory_type'] != 'open_thread' or target['subject'] != 'user'
                or (not remove and effective_status(target['status'], target['expires_at']) != 'active')
                or target['memory_scope'] == 'global'):
            return 'invalid_shared_task'
        existing = {card['id'] for card in self.participants(target['id'])}
        origin = target['character_id']
        if remove and origin in ids:
            return 'cannot_remove_task_owner'
        desired = (existing - set(ids)) if remove else (existing | set(ids) | {origin})
        if desired == {origin}:
            desired = set()
        if desired == existing:
            return 'unchanged_task_participants'
        # Revision change and grants are in the caller's single write transaction.
        self.storage.change_memory(target['id'], owner, character_id, session_id, target['revision'],
            dict(memory_scope='character'), 'unshare' if remove else 'share', source_id)
        with self.storage.connect() as conn:
            conn.execute('DELETE FROM memory_task_participants WHERE memory_id=?', (target['id'],))
            conn.executemany('INSERT INTO memory_task_participants(memory_id,character_id) VALUES (?,?)',
                             [(target['id'], cid) for cid in sorted(desired)])
        return None

    def apply(self, item, snapshots, context, owner, character_id, session_id, source_id, evidence, source_text):
        ids, error = self.validate(item, context, owner, evidence, source_text)
        if error:
            return error
        snapshot = snapshots.get(item.get('target_memory_id'))
        target = self.storage.memory_visible_in_session(snapshot['id'], owner, character_id, session_id) if snapshot else None
        if not target or target['revision'] != snapshot['revision']:
            return 'stale_or_unknown_target'
        try:
            return self.change_participants(target, owner, character_id, session_id, source_id, evidence,
                                            ids, remove=item['operation'] == 'unshare')
        except MemoryConflict:
            return 'conflicting_change'
