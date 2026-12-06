"""Read-only historical evidence, separate from effective memory and write targets."""
import json
import re

from .memory_retrieval import MemoryRanker
from .memory_policy import snapshot_visible, effective_status


class MemoryHistory:
    def __init__(self, storage):
        self.storage = storage

    def preference_references(self, session_id, memories):
        """Resolve demonstratives from authorized old quotes without rewriting preferences."""
        session = self.storage.get_session(session_id)
        if not session:
            return {}
        selected = {item.id for item in memories if item.memory_type == 'user_preference'
                    and item.status == 'active' and re.search(r'它|那种|那个|原来|之前|先前|以前', item.content)}
        if not selected:
            return {}
        owner, character = session['visitor_id'], session['character_id']
        references = {}
        with self.storage.connect() as conn:
            rows = conn.execute(f'''SELECT h.memory_id, h.snapshot_json FROM memory_history h
                JOIN memories ON memories.id=h.memory_id
                WHERE {self.storage._memory_scope_where('memories')}
                AND ({self.storage._memory_active_where('memories')})
                ORDER BY h.id DESC LIMIT 1000''', (owner, character, session_id, session_id))
            for row in rows:
                if row['memory_id'] not in selected:
                    continue
                old = json.loads(row['snapshot_json'])
                if old.get('memory_type') != 'user_preference' or not snapshot_visible(old, owner, character, session_id):
                    continue
                content = old['content']
                items = references.setdefault(row['memory_id'], [])
                if content not in items and len(items) < 3 and len(content) <= 420:
                    items.append(content)
        return references

    def recall(self, session_id, query, source_id=''):
        if not re.search(r'以前|最早|最初|原来|曾经|之前|说过|提过|约过|历史|完成过|取消过|昨天|前几天|上次|先前|当初|过期|到期|还在生效|ever|earliest|previous', query, re.I):
            return None
        session = self.storage.get_session(session_id)
        if not session:
            return None
        owner, character = session['visitor_id'], session['character_id']
        ranker = MemoryRanker(query)
        candidates = []
        with self.storage.connect() as conn:
            # The current row AND each old version must be visible. Sharing a task
            # does not expose its previously private versions to the new participant.
            rows = conn.execute(f'''SELECT h.*, source.created_at AS source_time FROM memory_history h
                JOIN memories ON memories.id=h.memory_id
                LEFT JOIN messages source ON source.id=json_extract(h.snapshot_json, '$.source_message_id')
                WHERE {self.storage._memory_scope_where('memories')}
                ORDER BY h.id DESC LIMIT 1000''', (owner, character, session_id, session_id))
            for row in rows:
                old = json.loads(row['snapshot_json'])
                if snapshot_visible(old, owner, character, session_id):
                    candidates.append(dict(kind='memory_revision', content=old['content'],
                        time=row['source_time'] or old.get('updated_at'), order=row['id'],
                        status='historical_version', action=row['action'],
                        subject=old.get('subject', 'unknown'), memory_type=old['memory_type'], memory_id=row['memory_id']))
            for row in conn.execute(f'''SELECT * FROM memories WHERE {self.storage._memory_scope_where()}
                    AND NOT ({self.storage._memory_active_where()}) ORDER BY updated_at DESC LIMIT 1000''',
                    (owner, character, session_id, session_id)):
                candidates.append(dict(kind='inactive_memory', content=row['content'], time=row['updated_at'],
                    status=effective_status(row['status'], row['expires_at']), subject=row['subject'],
                    memory_type=row['memory_type'], memory_id=row['id']))
            for row in conn.execute('''SELECT id, content, created_at, rowid AS message_order FROM messages
                    WHERE visitor_id=? AND character_id=? AND role='user' AND id!=?
                    ORDER BY rowid DESC LIMIT 1000''', (owner, character, source_id)):
                if ranker.keyword_score(row['content']) >= .25:
                    candidates.append(dict(kind='user_quote', content=row['content'], time=row['created_at'],
                                           message_id=row['id'], order=row['message_order'], status='past_utterance_not_current_fact'))
        # No excerpt truncation: a lost negation/condition changes the evidence.
        candidates = [item for item in candidates if len(item['content']) <= 600]
        earliest = bool(re.search(r'最早|最初|earliest', query, re.I))
        candidates.sort(key=lambda item: (item.get('time') or '', item.get('order', 0)), reverse=not earliest)
        candidates.sort(key=lambda item: ranker.keyword_score(item['content']), reverse=True)
        selected, seen = [], set()
        for item in candidates:
            # Identical wording can describe different tasks, or an archived
            # active version and the same task's now-completed record. Neither
            # identity nor evidence kind/status may be erased by text dedup.
            key = (item['kind'], item.get('memory_id') or item.get('message_id'),
                   item.get('subject'), item['status'], item.get('action'), item['content'])
            if key in seen:
                continue
            seen.add(key)
            selected.append(item)
            if len(selected) == 6:
                break
        return dict(coverage='bounded_not_exhaustive', items=selected,
                    rule='旧版本、已结束任务和原话片段只证明过去记录；引用、假设和请求不等于事实。'
                         '没有找到不能断言从未说过；最早只指本次找到的最早记录。')

    @staticmethod
    def render(context):
        if not context:
            return ''
        labels = {'completed': '已完成', 'retracted': '已撤销', 'expired': '已过期'}
        lines = ['历史与已结束事项查询（有范围和数量上限，非完整历史）：',
                 '以下已保存状态可直接用于回答；旧正文里的“还没做”是原任务说明，不能覆盖现在的已完成/已撤销状态。']
        for item in context['items']:
            if item['kind'] == 'inactive_memory':
                label = '当前已保存状态：' + labels.get(item['status'], item['status'])
            elif item['kind'] == 'memory_revision':
                label = f"历史版本，{item['action']} 操作前，不能作为当前状态"
            else:
                label = '用户过去原话，须区分举例/假设/请求与事实'
            if item.get('subject') == 'roleplay':
                label += '；扮演身份，不是现实用户资料'
            lines.append(f"- [{item.get('time', '')} / {label}] 原说明或原话：" + json.dumps(item['content'], ensure_ascii=False))
        if not context['items']:
            lines.append('本次在允许访问的记录中未找到相关历史。')
        lines.append(context['rule'])
        return '\n'.join(lines)
