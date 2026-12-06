"""One ranking policy for exact, bounded-memory recall and extraction context."""
import json
import math
import re

from .memory_policy import PROFILE_TYPES


SEMANTIC_RECALL_THRESHOLD = .28
KEYWORD_RECALL_THRESHOLD = .25
SEMANTIC_CANDIDATE_THRESHOLD = .18
STOP_TERMS = {'用户', '角色', '当前', '会话', '询问', '是否', '什么', '一个', '这个', '那个'}


def normalized_vector(value):
    if not isinstance(value, list) or not value:
        return None
    # Reject malformed legacy JSON without losing keyword retrieval for that row.
    if any(isinstance(x, bool) or not isinstance(x, (int, float)) for x in value):
        return None
    try:
        norm = math.hypot(*value)
        if norm == 0 or math.isnan(norm):
            return None
        if math.isfinite(norm):
            return [x / norm for x in value]
        # A finite vector can still have a norm beyond the float range.
        scale = max(abs(x) for x in value)
        if not scale or not math.isfinite(scale):
            return None
        scaled = [x / scale for x in value]
        if not all(math.isfinite(x) for x in scaled):
            return None
        norm = math.hypot(*scaled)
        return [x / norm for x in scaled]
    except (ValueError, OverflowError):
        return None


def vector_similarity(query, encoded):
    if query is None or not encoded:
        return 0.
    try:
        vector = normalized_vector(json.loads(encoded))
    except (TypeError, ValueError):
        return 0.
    if vector is None or len(vector) != len(query):
        return 0.
    return max(0., min(1., sum(a * b for a, b in zip(query, vector))))


def compact_text(text):
    return re.sub(r'[^\w\u4e00-\u9fff]+', '', (text or '').lower())


def terms(text):
    result = []
    for chunk in re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]+', (text or '').lower()):
        if len(chunk) < 2:
            continue
        result.append(chunk)
        if re.fullmatch(r'[\u4e00-\u9fff]+', chunk):
            result.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return set(result) - STOP_TERMS


class MemoryRanker:
    def __init__(self, query):
        self.query_terms = terms(query)
        self.query_compact = compact_text(query)

    def keyword_score(self, content):
        content_terms = terms(content)
        if not self.query_terms or not content_terms:
            return 0.
        overlap = min(len(self.query_terms & content_terms) / 3., 1.)
        compact = compact_text(content)
        phrase = .35 if self.query_compact and compact and (
            self.query_compact in compact or compact in self.query_compact) else 0.
        return min(overlap + phrase, 1.)

    def score(self, item, keyword, semantic=0., *, has_semantic=False):
        importance = float(.5 if item['importance'] is None else item['importance'])
        confidence = float(item['confidence'] or 0)
        tie = (importance, confidence, item['updated_at'], item['id'])
        if item['memory_type'] not in PROFILE_TYPES and semantic < SEMANTIC_RECALL_THRESHOLD and keyword < KEYWORD_RECALL_THRESHOLD:
            return (-1., *tie)
        type_score = {'stable_user_info': 1., 'user_preference': .85, 'relationship_progress': .7,
                      'open_thread': .6, 'recent_emotion': .4}.get(item['memory_type'], 0.)
        scope_score = {'global': 1., 'character': .75, 'session': .5}.get(item['memory_scope'], 0.)
        if has_semantic:
            score = semantic * .42 + keyword * .32 + importance * .14 + confidence * .07 + type_score * .03 + scope_score * .02
        else:
            score = keyword * .55 + importance * .22 + confidence * .10 + type_score * .08 + scope_score * .05
        return (score, *tie)


class _BestMemories:
    """At most k unique contents. k is small (normally 8 or 12)."""
    def __init__(self, limit):
        self.limit = limit
        self.entries = {}

    def add(self, row, score):
        if self.limit <= 0 or score[0] < 0:
            return
        key = (row['memory_scope'], row['memory_type'], row['content'])
        if key in self.entries and self.entries[key][0] >= score:
            return
        self.entries[key] = (score, row)
        if len(self.entries) > self.limit:
            del self.entries[min(self.entries, key=lambda key: self.entries[key][0])]

    def rows(self):
        return [entry[1] for entry in sorted(self.entries.values(), key=lambda entry: entry[0], reverse=True)]


def select_memories(rows, query, limit, query_vector=None):
    ranker = MemoryRanker(query)
    vector = normalized_vector(query_vector)
    lexical, hybrid = _BestMemories(limit), _BestMemories(limit)
    has_semantic = False
    for row in rows:
        keyword = ranker.keyword_score(row['content'])
        semantic = vector_similarity(vector, row['vector_json'])
        has_semantic = has_semantic or semantic > 0
        if keyword > 0:
            lexical.add(row, ranker.score(row, keyword))
        if vector is not None and (keyword > 0 or semantic >= SEMANTIC_CANDIDATE_THRESHOLD):
            hybrid.add(row, ranker.score(row, keyword, semantic, has_semantic=True))
    return hybrid.rows() if has_semantic else lexical.rows()
