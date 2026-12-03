"""Acceptance policy is testable without SQLite, HTTP or an LLM."""
import json
import unittest
from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

from campus_lite.features.novel.workspace_acceptance import (
    AcceptTextCommand, AcceptWorkspaceText, AcceptanceReceipt, AcceptanceVersion, SavedAcceptance,
)
from campus_lite.novel_workspace_errors import NovelWorkspaceConflictError, StoragePayloadError


class AcceptanceUseCaseTest(unittest.TestCase):
    def setUp(self):
        self.command = AcceptTextCommand('owner', 'project', 'chapter', 'version', 8, 'request', 'plan')
        self.basis = [{'settings_revision': 1}]
        self.receipt = AcceptanceReceipt('accept', 'version', 'task', True, 9)
        self.transaction = SimpleNamespace(revision=8, selected_plan_id='plan',
            find_request=Mock(return_value=None),
            version=Mock(return_value=AcceptanceVersion('正文', 'manual', self.basis)),
            basis=Mock(return_value=self.basis), prior_ready=Mock(return_value=True),
            plan_basis=Mock(return_value=self.basis), persist=Mock(return_value=self.receipt))

        @contextmanager
        def transaction(owner, project, chapter):
            self.assertEqual((owner, project, chapter), ('owner', 'project', 'chapter'))
            yield self.transaction

        self.use_case = AcceptWorkspaceText(SimpleNamespace(transaction=transaction))

    def test_valid_adoption_records_exact_command_and_basis(self):
        self.assertEqual(self.use_case.execute(self.command), self.receipt)
        command, basis, request = self.transaction.persist.call_args.args
        self.assertEqual(command, self.command)
        self.assertEqual(basis, self.basis)
        self.assertEqual(json.loads(request), {'version_id': 'version', 'plan_id': 'plan'})

    def test_replay_uses_original_receipt_before_revision_or_content_checks(self):
        receipt = replace(self.receipt, active=False, revision=100)
        self.transaction.find_request.return_value = SavedAcceptance('{"plan_id":"plan","version_id":"version"}', receipt)
        self.assertEqual(self.use_case.execute(replace(self.command, expected_revision=0)), receipt)
        self.transaction.version.assert_not_called()
        self.transaction.persist.assert_not_called()
        with self.assertRaisesRegex(NovelWorkspaceConflictError, '同一请求'):
            self.use_case.execute(replace(self.command, version_id='other'))
        self.transaction.persist.assert_not_called()

    def test_invalid_adoption_never_reaches_persistence(self):
        cases = [
            ({'version': AcceptanceVersion(' \n', 'manual', self.basis)}, {}, '空正文'),
            ({'version': AcceptanceVersion('模拟', 'legacy_mock', self.basis)}, {}, '旧模拟'),
            ({}, {'plan_id': 'other'}, '有效计划'),
            ({'prior_ready': False}, {}, '前文'),
            ({'version': AcceptanceVersion('正文', 'manual', [])}, {}, '依据'),
            ({'plan_basis': []}, {}, '计划已过期'),
            ({}, {'expected_revision': 7}, '作品已经变化'),
            ({}, {'expected_revision': True}, '作品已经变化'),
        ]
        for changes, command, message in cases:
            with self.subTest(message=message):
                self.setUp()
                for field, value in changes.items():
                    getattr(self.transaction, field).return_value = value
                with self.assertRaisesRegex(StoragePayloadError, message):
                    self.use_case.execute(replace(self.command, **command))
                self.transaction.persist.assert_not_called()

    def test_invalid_request_keys_fail_before_accessing_repository(self):
        self.use_case.repository.transaction = Mock(side_effect=AssertionError('must not open transaction'))
        for key in ('', ' ', 'x' * 121, None):
            with self.subTest(key=key), self.assertRaises(StoragePayloadError):
                self.use_case.execute(replace(self.command, request_key=key))
