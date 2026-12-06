"""Exact retrieval regressions with synthetic embeddings and temporary SQLite."""
import json
import random
from unittest.mock import patch

from campus_lite.features.relationship.memory import MemoryService
from campus_lite.features.relationship.memory_retrieval import (
    MemoryRanker, _BestMemories, normalized_vector, select_memories, vector_similarity,
)
from campus_lite.storage import Storage
from test_support import OfflineTestCase


class MemoryRetrievalTest(OfflineTestCase):
    def setUp(self):
        super().setUp()
        self.storage = Storage(self.test_root / 'retrieval.db')
        self.visitor, _ = self.storage.resolve_visitor('retrieval')
        self.session = self.storage.create_or_get_session(self.visitor, 'character')
        self.memory = MemoryService(self.storage)

    def add(self, content, vector=None, importance=.5, **changes):
        owner = changes.pop('visitor', self.visitor)
        session = changes.pop('session', self.session)
        character = changes.pop('character', 'character')
        provider = changes.pop('provider', 'stub')
        kind = changes.pop('kind', 'open_thread')
        mid = self.storage.add_memory(owner, session, character, kind, content, .9, None,
                                      importance, memory_scope=changes.pop('scope', 'session'), **changes)
        if vector is not None:
            self.storage.upsert_embedding('memory', mid, provider, vector)
        return mid

    def recall(self, text='unseen query', limit=8, vector=None, provider='stub'):
        return self.memory.recall(self.session, text, limit=limit,
                                 query_vector=[1., 0.] if vector is None else vector,
                                 embedding_provider=provider)

    def test_relevant_low_importance_memory_survives_more_than_200_vectors(self):
        with self.storage.transaction():
            for i in range(205):
                self.add(f'irrelevant record {i}', [0., 1.], importance=1.)
            target = self.add('quiet sanctuary', [1., 0.], importance=.35)
        self.assertEqual([m.id for m in self.recall(limit=1)], [target])

    def test_keyword_relevance_is_ranked_before_fts_result_limit(self):
        with self.storage.transaction():
            for i in range(12):
                self.add(f'alpha filler beta {i}', importance=1.)
            target = self.add('alpha beta', importance=.35)
        self.assertEqual([m.id for m in self.recall('alpha beta', limit=1, vector=[])], [target])

    def test_visibility_and_status_are_filtered_before_scoring(self):
        other_visitor, _ = self.storage.resolve_visitor('other')
        other_session = self.storage.create_or_get_session(other_visitor, 'character')
        same_user_session = self.storage.create_or_get_session(self.visitor, 'other-character')
        self.add('foreign visitor', [1., 0.], visitor=other_visitor, session=other_session, scope='global')
        self.add('foreign character', [1., 0.], session=same_user_session, character='other-character', scope='character')
        self.add('foreign session', [1., 0.], session=same_user_session, character='other-character')
        self.add('expired emotion', [1., 0.], kind='recent_emotion', expires_at='2000-01-01 00:00:00')
        for status in ['completed', 'retracted', 'expired']:
            mid = self.add(f'archived {status}', [1., 0.])
            # Keep a stale vector deliberately: read-side filters must still protect recall.
            with self.storage.connect() as conn:
                conn.execute('UPDATE memories SET status=? WHERE id=?', (status, mid))
        target = self.add('visible global', [1., 0.], session=same_user_session,
                          character='other-character', scope='global')
        seen = []
        original = MemoryRanker.keyword_score
        def score(ranker, content):
            seen.append(content)
            return original(ranker, content)
        with patch.object(MemoryRanker, 'keyword_score', score):
            self.assertEqual([m.id for m in self.recall()], [target])
        self.assertEqual(seen, ['visible global'])

    def test_provider_and_dimensions_do_not_mix(self):
        target = self.add('matching provider', [.7, .7])
        self.add('wrong provider', [1., 0.], provider='other')
        self.add('wrong dimension', [1., 0., 0.])
        self.assertEqual([m.id for m in self.recall()], [target])

    def test_invalid_stored_vectors_do_not_break_text_recall(self):
        for value in ['{bad', '{}', 'null', '2', '[true, 0]', '["one", 0]', '[NaN, 0]', '[Infinity, 0]', '[0, 0]']:
            with self.subTest(vector=value):
                mid = self.add('alpha beta', [1., 0.])
                with self.storage.connect() as conn:
                    conn.execute('UPDATE embeddings SET vector_json=? WHERE owner_id=?', (value, mid))
                self.assertEqual([m.id for m in self.recall('alpha beta')], [mid])
                self.storage.delete_memory_item(mid, self.visitor, 'character', self.session)

    def test_invalid_query_vectors_and_missing_provider_fall_back_to_keywords(self):
        mid = self.add('alpha beta', [1., 0.])
        for vector in [[], [0., 0.], [True, 0], [float('nan'), 1], ['bad', 0]]:
            with self.subTest(vector=vector):
                self.assertEqual([m.id for m in self.recall('alpha beta', vector=vector)], [mid])
        self.assertEqual([m.id for m in self.recall('alpha beta', provider=None)], [mid])
        self.assertEqual(self.recall(provider=None), [])

    def test_no_positive_vector_signal_uses_keyword_weights(self):
        # Low importance exact phrase outranks high importance loose terms only with lexical weights.
        low = self.add('alpha beta', [0., 1.], importance=.35)
        self.add('alpha filler beta', [0., 1.], importance=1.)
        self.assertEqual([m.id for m in self.recall('alpha beta', limit=1)], [low])

    def test_combines_keyword_only_and_semantic_only_memories(self):
        lexical = self.add('alpha beta')
        semantic = self.add('quiet sanctuary', [1., 0.])
        self.assertEqual({m.id for m in self.recall('alpha beta')}, {lexical, semantic})
        self.assertEqual(len(self.recall('alpha beta', limit=1)), 1)

    def test_final_hybrid_rank_not_cosine_alone_selects_winner(self):
        self.add('quiet sanctuary', [1., 0.], importance=.8)
        target = self.add('alpha beta', [.8, .6], importance=.5)
        self.assertEqual([m.id for m in self.recall('alpha beta', limit=1)], [target])

    def test_duplicate_contents_do_not_consume_result_slots(self):
        other_session = self.storage.create_or_get_session(self.visitor, 'other')
        strongest = self.add('shared preference', [1., 0.], scope='global', importance=.9)
        weak = self.add('shared preference', [1., 0.], session=other_session, character='other', scope='session')
        with self.storage.connect() as conn:
            conn.execute("UPDATE memories SET memory_scope='global' WHERE id=?", (weak,))
        second = self.add('different preference', [.8, .6])
        self.assertEqual([m.id for m in self.recall(limit=2)], [strongest, second])

    def test_zero_negative_limits_do_not_scan_or_return_results(self):
        with patch.object(self.storage, 'iter_recall_memories') as scan:
            for limit in [0, -1]:
                self.assertEqual(self.recall(limit=limit), [])
            scan.assert_not_called()

    def test_unrelated_profiles_are_not_used_as_recall_filler(self):
        self.add('loves apples', [0., 1.], kind='user_preference', importance=1.)
        self.assertEqual(self.recall(), [])

    def test_generic_words_do_not_match_every_user_profile(self):
        self.add('用户喜欢苹果', kind='user_preference', importance=1.)
        self.assertEqual(self.recall('用户 当前 什么', vector=[]), [])

    def test_stream_selection_matches_full_sort_with_bounded_unique_candidates(self):
        rng = random.Random(47)
        rows = [dict(id=f'{i:04}', memory_scope='session', memory_type='open_thread',
                     content=f'alpha beta {i % 65}' if i % 3 else f'sanctuary {i % 65}',
                     importance=rng.random(), confidence=.9, updated_at='2026-12-06 00:00:00',
                     vector_json=json.dumps([rng.random(), rng.random()])) for i in range(1000)]
        ranker = MemoryRanker('alpha beta')
        query = normalized_vector([1., 0.])
        exhaustive = []
        for row in rows:
            keyword, semantic = ranker.keyword_score(row['content']), vector_similarity(query, row['vector_json'])
            score = ranker.score(row, keyword, semantic, has_semantic=True)
            if (keyword > 0 or semantic >= .18) and score[0] >= 0:
                exhaustive.append((score, row))
        expected, seen = [], set()
        for score, row in sorted(exhaustive, key=lambda item: item[0], reverse=True):
            key = (row['memory_scope'], row['memory_type'], row['content'])
            if key not in seen:
                expected.append(row['id'])
                seen.add(key)
        original, peak = _BestMemories.add, []
        def add(best, row, score):
            original(best, row, score)
            peak.append(len(best.entries))
        for order in [rows, list(reversed(rows))]:
            with patch.object(_BestMemories, 'add', add):
                actual = select_memories(iter(order), 'alpha beta', 8, [1., 0.])
            self.assertEqual([row['id'] for row in actual], expected[:8])
        self.assertLessEqual(max(peak), 8)

    def test_large_finite_vector_values_do_not_overflow(self):
        target = self.add('sanctuary', [1e300, 1e300])
        self.assertEqual([m.id for m in self.recall(vector=[1e300, 1e300])], [target])

    def test_stream_is_closed_if_ranking_fails(self):
        closed = []
        def rows(*args):
            try:
                yield {}
            finally:
                closed.append(True)
        with patch.object(self.storage, 'iter_recall_memories', rows), self.assertRaises(KeyError):
            self.recall()
        self.assertEqual(closed, [True])
