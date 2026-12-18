import re
from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applications.models import Application
from . import ai
from .models import Assessment, Profile, Run, ScoringSettings
from .providers import JSearchProvider, normalize
from .services import enqueue_score, persist_posting, scored_postings, work_once
from .tests import raw_job, match


@override_settings(OPENAI_API_KEY='fake-key', JSEARCH_API_KEY='fake-search-key', OPENAI_MODEL='test-model')
class ManualDiscoveryTests(TestCase):
    def setUp(self):
        self.profile = Profile.objects.create(confirmed=True, version=1, skills='Python')
        self.job = persist_posting(normalize(raw_job(work_arrangement='Hybrid', apply_options=[
            {'publisher': 'Indeed', 'apply_link': 'https://example.com/indeed'},
            {'publisher': 'Indeed', 'apply_link': 'https://example.com/other'},
        ])))
        self.other = persist_posting(normalize(dict(raw_job('other'), employer_name='A Co',
            job_title='Analyst', job_publisher='Other Board', job_description='Python Django')))
        self.settings_url = reverse('discovery:settings')
        self.list_url = reverse('discovery:list')
        self.detail_url = reverse('discovery:detail', args=[self.job.pk])
        self.custom = dict(prompt='Give credit for related projects.', skills_weight=20, experience_weight=80)

    def ids(self, **params):
        result = self.client.get(self.list_url, params)
        return [job.pk for job in result.context['page_obj']]

    @patch('discovery.ai.OpenAI')
    @patch.object(JSearchProvider, '_request')
    def test_keyword_search_and_retry_never_call_openai(self, provider, client):
        self.profile.delete()
        provider.side_effect = [ai.ServiceError('Offline'), {'status': 'OK', 'data': {'jobs': [raw_job()]}}]
        with override_settings(OPENAI_API_KEY=''):
            self.client.post(reverse('discovery:search'), {
                'query': 'Python', 'country': 'CA', 'work_style': 'remote',
                'employment_type': 'PARTTIME', 'date_posted': 'week'})
            work_once()
            first = Run.objects.get()
            self.assertEqual(first.state, 'failed')
            self.client.post(reverse('discovery:retry', args=[first.pk]))
            work_once()
            query = parse_qs(urlsplit(provider.call_args.args[0].full_url).query)
            self.assertEqual(query['query'], ['Python'])
            self.assertEqual(query['country'], ['ca'])
            self.assertEqual(query['work_from_home'], ['true'])
            self.assertEqual(query['employment_types'], ['PARTTIME'])
            self.assertEqual(self.ids(), [self.job.pk])
            refreshed = self.client.get(self.list_url, HTTP_X_RESULTS='search')
            self.assertContains(refreshed, 'id="new-choices"')
            self.assertContains(refreshed, 'value="LinkedIn"')
            self.assertCountEqual(self.ids(scope='all'), [self.job.pk, self.other.pk])
            self.assertEqual(self.ids(run=first.pk), [])
            client.assert_not_called()

    @patch.object(JSearchProvider, 'pages')
    @patch('discovery.ai.OpenAI')
    def test_filters_source_counts_and_navigation_stay_local(self, client, pages):
        self.job.posted_at = timezone.now() - timedelta(hours=3)
        self.job.save()
        day = timezone.localdate(self.job.posted_at)
        self.assertEqual(self.ids(q='Engineer "backend development"', role='python', company='Exam',
            work_style='hybrid', publisher='Indeed', assessment='unscored',
            age='custom', start=day, end=day), [self.job.pk])
        self.assertEqual(self.ids(q='"Python Django"'), [self.other.pk])
        self.assertEqual(self.ids(q='Python missing'), [])
        self.assertEqual(self.ids(age='1'), [self.job.pk])
        self.assertEqual(self.ids(age='custom', start=day + timedelta(days=1), end=day), [])
        self.assertEqual(self.ids(sort='company'), [self.other.pk, self.job.pk])
        self.assertEqual(self.ids(sort='role'), [self.other.pk, self.job.pk])
        self.assertEqual(self.ids(), [self.job.pk, self.other.pk])
        page = self.client.get(self.settings_url)
        counts = {entry['publisher']: entry['count'] for entry in page.context['sources']}
        self.assertEqual(counts, {'Indeed': 1, 'LinkedIn': 1, 'Other Board': 1})
        self.assertNotContains(page, 'fake-key')
        self.assertNotContains(page, 'fake-search-key')
        self.assertContains(page, 'scope=all&amp;publisher=Indeed')
        detail = self.client.get(self.detail_url, {'filters': 'scope=all&publisher=Indeed&page=2'})
        self.assertContains(detail, '/discover/?scope=all&amp;publisher=Indeed&amp;page=2')
        client.assert_not_called()
        pages.assert_not_called()

    @patch('discovery.ai.OpenAI')
    def test_preview_matches_worker_prompt_and_settings_are_snapshotted(self, client):
        preview = self.client.post(self.settings_url, dict(self.custom, action='preview'))
        prompt = preview.context['preview']['prompt']
        self.assertIn(ai.DOCUMENT_RULES, prompt)
        self.assertFalse(ScoringSettings.objects.exists())
        bad = self.client.post(self.settings_url, dict(self.custom, skills_weight=40, action='save'))
        self.assertContains(bad, 'must total 100%')
        self.assertFalse(ScoringSettings.objects.exists())
        self.client.post(self.settings_url, dict(self.custom, action='save'))
        run = enqueue_score(self.job.pk)
        self.client.post(self.settings_url, {'action': 'restore'})
        client.assert_not_called()
        parse = client.return_value.responses.parse
        parse.return_value.status = 'completed'
        parse.return_value.usage = None
        parse.return_value.output_parsed = match()
        work_once()
        self.assertEqual(parse.call_args.kwargs['input'][0]['content'], prompt)
        score = Assessment.objects.get()
        self.assertEqual(score.score, 55)
        self.assertEqual(score.scoring, run.scoring)
        self.assertEqual(self.ids(assessment='stale'), [self.job.pk])
        self.assertContains(self.client.get(self.detail_url), self.custom['prompt'])
        self.client.post(self.settings_url, dict(self.custom, action='save'))
        self.assertEqual(self.ids(assessment='scored', min_score=55), [self.job.pk])
        self.assertIsNone(enqueue_score(self.job.pk))
        for change in [{'prompt': 'Different'}, {'skills_weight': 30, 'experience_weight': 70}]:
            self.client.post(self.settings_url, dict(self.custom, **change, action='save'))
            self.assertEqual(self.ids(assessment='stale'), [self.job.pk])
        parse.assert_called_once()

    @patch('discovery.ai.assess', return_value=match())
    def test_fragments_show_progress_and_scores_independently(self, assess):
        first = enqueue_score(self.job.pk)
        enqueue_score(self.other.pk)
        self.assertContains(self.client.get(self.list_url, HTTP_X_RESULTS='1'), 'Queued', count=2)
        work_once()
        results = self.client.get(self.list_url, {'sort': 'score'}, HTTP_X_RESULTS='1')
        self.assertContains(results, '80/100')
        self.assertContains(results, 'Queued', count=1)
        self.assertNotContains(results, '<html')
        self.assertContains(self.client.get(self.detail_url, HTTP_X_RESULTS='1'), 'Strong Python match')
        self.assertEqual(self.client.post(reverse('discovery:retry', args=[first.pk])).status_code, 404)
        assess.assert_called_once()

    def test_result_links_open_panel_with_full_page_fallback(self):
        page = self.client.get(self.list_url).content.decode()
        links = [tag for tag in re.findall(r'<a [^>]*>', page) if f'href="{self.detail_url}?' in tag]
        self.assertEqual(len(links), 2)  # Title and View details; the score link needs a score.
        for link in links:
            self.assertIn(f'data-panel="{self.job.pk}"', link)
        self.assertIn('id="job-panel"', page)

    def test_panel_fragment_is_separate_from_page_and_assessment(self):
        self.job.description = '<script>alert(1)</script>'
        self.job.save()
        panel = self.client.get(self.detail_url, HTTP_X_RESULTS='panel')
        self.assertContains(panel, '&lt;script&gt;')
        for text in ['<script>', '<html', 'id="job-results"', 'id="job-error"']:
            self.assertNotContains(panel, text)
        self.assertContains(panel, 'Score with AI')
        self.assertContains(panel, f'href="{self.detail_url}" target="_blank"')
        page = self.client.get(self.detail_url)
        self.assertContains(page, '<html')
        self.assertContains(page, 'id="job-results"', count=1)
        self.assertNotContains(self.client.get(self.detail_url, HTTP_X_RESULTS='1'), 'Job description')

    def test_panel_save_stays_on_page_and_is_idempotent(self):
        url = reverse('discovery:save', args=[self.job.pk])
        first = self.client.post(url, HTTP_X_RESULTS='1')
        self.assertEqual(first.status_code, 200)
        application = Application.objects.get()
        self.assertEqual(first.json(), {'url': application.get_absolute_url()})
        self.assertEqual(self.client.post(url, HTTP_X_RESULTS='1').json(), first.json())
        self.assertEqual(Application.objects.count(), 1)
        self.assertContains(self.client.get(self.detail_url, HTTP_X_RESULTS='panel'), 'View saved application')
        self.assertRedirects(self.client.post(url), application.get_absolute_url())

    def test_original_score_remains_current_under_defaults(self):
        Assessment.objects.create(posting=self.job, cache_key='original', profile_version=1,
            content_hash=self.job.content_hash, model='test-model', rubric=ai.LEGACY_RUBRIC,
            skills_points=50, experience_points=23, score=73, explanation='Old score')
        self.assertEqual(scored_postings().get(pk=self.job.pk).current_score, 73)
        self.assertIsNone(enqueue_score(self.job.pk))
        self.assertContains(self.client.get(self.detail_url), '50/70')
        self.client.post(self.settings_url, dict(self.custom, action='save'))
        self.assertEqual(self.ids(assessment='stale'), [self.job.pk])
