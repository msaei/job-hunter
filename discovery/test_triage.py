from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.models import Application
from .models import Assessment, Posting, Profile, Run
from .providers import JSearchProvider, normalize
from .services import enqueue_score, enqueue_search, persist_posting, work_once
from .tests import match, raw_job


@override_settings(OPENAI_API_KEY='test-only', JSEARCH_API_KEY='test-only', OPENAI_MODEL='test-model')
class TriageTests(TestCase):
    def setUp(self):
        Profile.objects.create(pk=1, confirmed=True, version=1, skills='Python')
        self.jobs = [persist_posting(normalize(raw_job(f'job-{i}'))) for i in range(3)]
        self.url = reverse('discovery:bulk')

    def post(self, action, *jobs, **kwargs):
        return self.client.post(self.url, {'action': action, 'posting': [job.pk for job in jobs]},
                                HTTP_X_RESULTS='1', **kwargs)

    def ids(self, **params):
        page = self.client.get(reverse('discovery:list'), {'scope': 'all', **params})
        return {job.pk for job in page.context['page_obj']}

    def test_jobs_move_between_lists(self):
        first, second, third = self.jobs
        self.assertEqual(self.post('remove', first).json()['message'], '“Python Engineer” removed.')
        self.assertEqual(self.post('archive', second, third).json()['message'], '2 jobs archived.')
        self.assertEqual(self.ids(), set())
        self.assertEqual(self.ids(show='removed'), {first.pk})
        self.assertEqual(self.ids(show='archived'), {second.pk, third.pk})
        self.assertEqual(self.ids(show='archived', q='missing'), set())
        self.post('restore', first, second)
        self.assertEqual(self.ids(), {first.pk, second.pk})

    def test_row_button_ignores_ticked_jobs_and_keeps_filters_without_javascript(self):
        response = self.client.post(self.url, {'remove': self.jobs[0].pk, 'posting': [self.jobs[1].pk],
                                               'filters': 'scope=all&q=Python'})
        self.assertRedirects(response, '/discover/?scope=all&q=Python')
        self.assertEqual(self.ids(), {self.jobs[1].pk, self.jobs[2].pk})

    def test_actions_match_the_current_list(self):
        self.post('archive', self.jobs[0])
        self.post('remove', self.jobs[1])
        for show, expected in [('', {'archive', 'remove', 'save'}), ('archived', {'restore', 'remove', 'save'}),
                               ('removed', {'restore'})]:
            page = self.client.get(reverse('discovery:list'), {'scope': 'all', 'show': show})
            for action in ['archive', 'remove', 'restore', 'save']:
                check = self.assertContains if action in expected else self.assertNotContains
                check(page, f'name="action" value="{action}"')

    def test_removed_job_stays_hidden_when_found_again(self):
        self.post('remove', self.jobs[0])
        fresh = raw_job('job-0') | {'job_description': 'Updated description'}
        with patch.object(JSearchProvider, 'pages', return_value=[[fresh, raw_job('job-1')]]):
            run = enqueue_search({'query': 'Python', 'country': 'us', 'date_posted': 'all'})
            work_once()
        page = self.client.get(reverse('discovery:list'), {'run': run.pk})
        self.assertEqual([job.pk for job in page.context['page_obj']], [self.jobs[1].pk])
        self.assertContains(page, '1 job from this search is archived or removed.')
        job = Posting.objects.get(pk=self.jobs[0].pk)
        self.assertEqual((job.disposition, job.description), ('removed', 'Updated description'))
        self.assertEqual(Posting.objects.count(), 3)

    def test_removing_cancels_queued_but_not_running_scores(self):
        queued, running, archived = [enqueue_score(job.pk) for job in self.jobs]
        Run.objects.filter(pk=running.pk).update(state=Run.State.RUNNING, heartbeat_at=timezone.now())
        self.post('remove', *self.jobs[:2])
        self.post('archive', self.jobs[2])
        states = dict(Run.objects.values_list('pk', 'state'))
        self.assertEqual(states, {queued.pk: 'cancelled', running.pk: 'running', archived.pk: 'queued'})

    def test_scores_survive_removal_and_restore(self):
        with patch('discovery.ai.assess', return_value=match()):
            enqueue_score(self.jobs[0].pk)
            work_once()
        self.post('remove', self.jobs[0])
        self.assertEqual(Assessment.objects.count(), 1)
        self.post('restore', self.jobs[0])
        self.assertEqual(self.ids(assessment='scored'), {self.jobs[0].pk})

    def test_bulk_save_does_not_duplicate(self):
        self.post('save', self.jobs[0])
        self.assertEqual(self.post('save', *self.jobs).status_code, 200)
        self.assertEqual(Application.objects.count(), 3)
        self.post('remove', self.jobs[0])
        self.assertEqual(Application.objects.count(), 3)

    def test_invalid_requests_change_nothing(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        for data in [{'action': 'score', 'posting': [self.jobs[0].pk]}, {'action': 'remove'},
                     {'posting': [self.jobs[0].pk]}, {'action': 'remove', 'posting': ['x']},
                     {'action': 'remove', 'posting': [self.jobs[0].pk, 999999]},
                     {'action': 'remove', 'posting': list(range(1, 27))}]:
            with self.subTest(data=data):
                self.assertEqual(self.client.post(self.url, data, HTTP_X_RESULTS='1').status_code, 400)
        self.assertFalse(Posting.objects.exclude(disposition='').exists())
        self.assertFalse(Run.objects.exists())
