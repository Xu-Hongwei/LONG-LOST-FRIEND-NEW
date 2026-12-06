"""Acceptance clock and corpus controls, without network or production data."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import sqlite3
import sys

from test_support import OfflineTestCase
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts'))
from evaluate_long_chat import BASE_TIME, ScenarioClock, validate_fixture
from campus_lite.storage import Storage
from campus_lite.features.relationship.memory import MemoryService
from campus_lite.features.relationship.memory_policy import expiration
import campus_lite.features.relationship.memory_policy as policy


class LongChatEvaluationTest(OfflineTestCase):
    def fixture(self):
        return dict(id='synthetic',criteria=[dict(id='c',description='check',severity='P1')],
            turns=[dict(character='a',text=f'synthetic {i}',day=0,
                        checks=[dict(criterion='c',expectation='expected')]) for i in range(50)])

    def test_fixture_requires_fifty_frozen_checks_and_monotonic_days(self):
        fixture=self.fixture()
        self.assertEqual(validate_fixture(fixture),fixture)
        for mutation in ('count','day','check','visitor'):
            value=deepcopy(fixture)
            if mutation=='count':value['turns'].pop()
            if mutation=='day':value['turns'][0]['day']=1
            if mutation=='check':value['turns'][4]['checks'][0]['criterion']='invented'
            if mutation=='visitor':value['turns'][4]['visitor']='unbounded'
            with self.assertRaises(ValueError):validate_fixture(value)

    def test_python_and_sqlite_clock_agree_and_expiry_reaches_all_readers(self):
        clock=ScenarioClock()
        original=policy.datetime
        with clock.install(self.test_root):
            store=Storage(self.test_root/'clock.db')
            visitor,_=store.resolve_visitor('synthetic')
            sid=store.create_or_get_session(visitor,'test')
            clock.set_turn(0,1)
            source=store.add_message(sid,visitor,'test','user','临时安静')
            stamp=store.get_message(source)['created_at']
            self.assertEqual(stamp,(BASE_TIME+timedelta(minutes=1)).strftime('%Y-%m-%d %H:%M:%S'))
            mid=store.add_memory(visitor,sid,'test','user_preference','临时安静',.9,source,
                memory_scope='session',subject='user',expires_at=expiration('user_preference',stamp,2))
            memory=MemoryService(store)
            self.assertEqual(memory.list_memories(sid)[0].status,'active')
            self.assertTrue(memory.recall(sid,'临时安静'))
            clock.set_turn(2,2)
            self.assertEqual(memory.list_memories(sid)[0].status,'expired')
            self.assertEqual(memory.recall(sid,'临时安静'),[])
            self.assertEqual(policy.datetime.now(policy.timezone.utc),clock.current)
            with store.connect() as conn:
                self.assertEqual(conn.execute("SELECT datetime('2026-12-01 12:00:00','+2 hours')").fetchone()[0], '2026-12-01 14:00:00')
        self.assertIs(policy.datetime,original)

    def test_clock_refuses_database_outside_isolated_root(self):
        with ScenarioClock().install(self.test_root):
            with self.assertRaises(ValueError):sqlite3.connect(Path.cwd()/'data'/'campus_lite.db')
            with self.assertRaises(ValueError):sqlite3.connect('file:outside.db',uri=True)

    def test_source_dates_and_same_day_rewards_share_the_clock(self):
        from campus_lite.features.relationship.bond_policy import score_events,CONTEXT_FIELDS
        from campus_lite.features.relationship.bond import CharacterBondService
        clock=ScenarioClock()
        with clock.install(self.test_root):
            store=Storage(self.test_root/'bond.db')
            prior=CharacterBondService(store).default_bond()
            def event(text):return dict(event_type='trust_signal',evidence_grade='explicit',evidence_text=text,**CONTEXT_FIELDS)
            clock.set_turn(0,1)
            first=event('可靠')
            score_events([first],[],prior,clock.current.isoformat())
            clock.set_turn(0,2)
            second=event('值得信赖')
            self.assertEqual(score_events([second],[first],prior,clock.current.isoformat())['trust_level'],0.)
            clock.set_turn(1,3)
            self.assertEqual(score_events([second],[first],prior,clock.current.isoformat())['trust_level'],.02)
