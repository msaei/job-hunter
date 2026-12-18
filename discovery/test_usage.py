import io
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.db import DatabaseError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import ai
from .models import AIUsage, Run
from .services import work_once
from .tests import match


def response(**kwargs):
    return SimpleNamespace(**(dict(status='completed', output_parsed=match(),
                                   usage=SimpleNamespace(input_tokens=1200, output_tokens=300)) | kwargs))


@override_settings(OPENAI_API_KEY='test-only', OPENAI_MODEL='test-model', AI_DAILY_CALL_LIMIT=2)
@patch('discovery.ai.OpenAI')
class UsageTests(TestCase):
    def call(self):
        return ai.structured_response(ai.MatchResult, 'Assess', {}, purpose='score')

    def test_success_and_failure_are_recorded_and_shown(self, client):
        client.return_value.responses.parse.side_effect = [response(), response(output_parsed=None)]
        self.call()
        with self.assertRaises(ai.ServiceError):
            self.call()
        good, bad = AIUsage.objects.order_by('pk')
        self.assertEqual((good.outcome, good.purpose, good.model), ('success', 'score', 'test-model'))
        self.assertEqual((good.input_tokens, good.output_tokens), (1200, 300))
        self.assertIsNotNone(good.latency_ms)
        # An unusable answer is still billed.
        self.assertEqual((bad.outcome, bad.input_tokens), ('failed', 1200))
        page = self.client.get(reverse('discovery:settings'))
        self.assertContains(page, '2 of 2 AI calls used (1 failed)')

    def test_limit_blocks_before_calling_openai_and_resets_daily(self, client):
        client.return_value.responses.parse.return_value = response()
        self.call()
        self.call()
        with self.assertRaisesMessage(ai.ServiceError, 'Daily AI limit of 2'):
            self.call()
        self.assertEqual(client.return_value.responses.parse.call_count, 2)
        self.assertEqual(AIUsage.objects.count(), 2)
        AIUsage.objects.update(created_at=timezone.now() - timedelta(days=1))
        self.call()

    def test_usage_write_failure_keeps_the_paid_result(self, client):
        client.return_value.responses.parse.return_value = response()
        with patch('discovery.ai.AIUsage.objects.filter', side_effect=DatabaseError('private')), \
                patch('discovery.ai.usage_today', return_value={'calls': 1}), \
                self.assertLogs('discovery', 'ERROR') as logs:
            self.assertEqual(self.call().skills_points, 95)
        self.assertNotIn('private', ''.join(logs.output))


class WorkerLoggingTests(TestCase):
    def test_unexpected_error_is_logged_without_its_message(self):
        run = Run.objects.create(kind='search', profile_version=0)
        with patch('discovery.services.fetch_jobs', side_effect=RuntimeError('private text')), \
                self.assertLogs('discovery', 'ERROR') as logs:
            work_once()
        output = ''.join(logs.output)
        self.assertIn(f'Run {run.pk} (search) failed: RuntimeError at services.py:', output)
        self.assertNotIn('private text', output)

    @patch('discovery.management.commands.discovery_worker.time.sleep')
    @patch('discovery.management.commands.discovery_worker.work_once')
    def test_worker_survives_unexpected_error(self, work, sleep):
        work.side_effect = [DatabaseError('private'), KeyboardInterrupt]
        with self.assertLogs('discovery', 'ERROR') as logs:
            call_command('discovery_worker', stdout=io.StringIO())
        self.assertEqual(work.call_count, 2)
        sleep.assert_called_once_with(5)
        self.assertNotIn('private', ''.join(logs.output))
        work.side_effect = DatabaseError('private')
        with self.assertLogs('discovery', 'ERROR'), self.assertRaises(CommandError):
            call_command('discovery_worker', once=True, stdout=io.StringIO())
