from datetime import timedelta
from importlib import import_module

from django.apps import apps
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Assessment, Posting, Profile, Run
from .providers import normalize
from .resumes import html_text
from .services import enqueue_score, enqueue_search, persist_posting, scored_postings, work_once
from .tests import match, raw_job
from unittest.mock import patch


@override_settings(OPENAI_API_KEY='test-only', JSEARCH_API_KEY='test-only', OPENAI_MODEL='test-model')
class RegressionTests(TestCase):
    def setUp(self):
        self.profile = Profile.objects.create(pk=1, confirmed=True, version=1, skills='Python')
        self.posting = persist_posting(normalize(raw_job()))

    def score(self):
        with patch('discovery.ai.assess', return_value=match()):
            enqueue_score(self.posting.pk)
            work_once()

    def test_text_ending_in_ampersand_term_is_kept(self):
        self.assertEqual(html_text('Work at AT&T'), 'Work at AT&T')
        self.assertEqual(html_text('<p>Python</p>R&D'), 'Python' + 'R&D')

    def test_sparse_refresh_keeps_description_url_and_score(self):
        self.score()
        persist_posting(normalize(raw_job() | {'job_description': '', 'job_apply_link': ''}))
        refreshed = scored_postings().get()
        for field in ['description', 'url', 'canonical_url', 'content_hash']:
            self.assertEqual(getattr(refreshed, field), getattr(self.posting, field))
        self.assertTrue(refreshed.url)
        self.assertEqual(refreshed.current_score, 80)

    def test_only_scored_content_makes_a_score_stale(self):
        self.score()
        persist_posting(normalize(raw_job() | {'job_location': 'Remote, US', 'job_employment_type': 'Contract'}))
        self.assertEqual(Posting.objects.get().location, 'Remote, US')
        self.assertEqual(scored_postings().get().current_score, 80)
        persist_posting(normalize(raw_job() | {'job_description': 'Rust only'}))
        self.assertIsNone(scored_postings().get().current_score)

    def test_hash_migration_keeps_current_current_and_stale_stale(self):
        for number, old_hash in enumerate(['old-current', 'old-stale']):
            Assessment.objects.create(posting=self.posting, cache_key=str(number), profile_version=1,
                content_hash=old_hash, model='test-model', rubric='x', skills_points=1,
                experience_points=1, score=number, explanation='x')
        expected = self.posting.content_hash
        Posting.objects.update(content_hash='old-current')
        before = Posting.objects.get().retrieved_at
        import_module('discovery.migrations.0003_scored_content_hash').rehash(apps, None)
        posting = Posting.objects.get()
        self.assertEqual(posting.content_hash, expected)
        self.assertEqual(posting.retrieved_at, before)
        self.assertEqual(list(Assessment.objects.order_by('pk').values_list('content_hash', flat=True)),
                         [expected, 'old-stale'])

    def test_outdated_queued_score_is_replaced_but_running_one_is_kept(self):
        first = enqueue_score(self.posting.pk)
        self.assertEqual(enqueue_score(self.posting.pk).pk, first.pk)
        Profile.objects.update(skills='Go', version=2)
        second = enqueue_score(self.posting.pk)
        first.refresh_from_db()
        self.assertEqual(first.state, Run.State.CANCELLED)
        self.assertEqual(second.profile_facts['skills'], 'Go')
        Run.objects.filter(pk=second.pk).update(state=Run.State.RUNNING, heartbeat_at=timezone.now())
        Profile.objects.update(skills='Rust', version=3)
        third = enqueue_score(self.posting.pk)
        second.refresh_from_db()
        self.assertEqual(second.state, Run.State.RUNNING)
        self.assertNotEqual(third.pk, second.pk)

    def test_queued_search_can_be_cancelled_and_retried(self):
        run = enqueue_search({'query': 'Python', 'country': 'us', 'date_posted': 'all'})
        url = reverse('discovery:cancel', args=[run.pk])
        self.assertContains(self.client.get(reverse('discovery:list')), url)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertContains(self.client.post(url, follow=True), 'Retry search')
        run.refresh_from_db()
        self.assertEqual(run.state, Run.State.CANCELLED)
        self.assertFalse(work_once())
        self.client.post(reverse('discovery:retry', args=[run.pk]))
        self.assertEqual(Run.objects.filter(state=Run.State.QUEUED).count(), 1)

    def test_started_search_is_not_cancelled(self):
        run = enqueue_search({'query': 'Python', 'country': 'us', 'date_posted': 'all'})
        Run.objects.update(state=Run.State.RUNNING, heartbeat_at=timezone.now() - timedelta(seconds=1))
        self.assertContains(self.client.post(reverse('discovery:cancel', args=[run.pk]), follow=True), 'already started')
        run.refresh_from_db()
        self.assertEqual(run.state, Run.State.RUNNING)

    def test_discarding_draft_restores_confirmed_profile(self):
        Profile.objects.update(draft={'skills': 'DRAFT', 'experience': '', 'target_roles': ''})
        url = reverse('discovery:profile')
        self.assertContains(self.client.get(url), 'Discard draft')
        response = self.client.post(url, {'action': 'discard'}, follow=True)
        self.assertNotContains(response, 'DRAFT')
        self.profile.refresh_from_db()
        self.assertEqual((self.profile.skills, self.profile.version, self.profile.draft), ('Python', 1, {}))
