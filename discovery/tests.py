import io
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError, URLError

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from pydantic import ValidationError

from applications.models import Application
from . import ai
from .forms import ResumeForm
from .models import Profile, Posting, Assessment, Run
from .providers import JSearchProvider, normalize
from .resumes import resume_text
from .services import (enqueue_search, enqueue_score, save_posting, scored_postings, persist_posting,
                       work_once, expire_interrupted_runs, assessment_key)
from .utils import canonical_url


def raw_job(identifier='job-1', **kwargs):
    return dict(job_id=identifier, employer_name='Example', job_title='Python Engineer',
                job_description='Python and Django. Two years of backend development.',
                job_apply_link=f'https://jobs.example.com/{identifier}?utm_source=board',
                job_publisher='LinkedIn', job_city='New York', job_country='US',
                job_is_remote=True, job_employment_type='FULLTIME', **kwargs)


def match():
    return ai.MatchResult(skills_points=95, experience_points=45, explanation='Strong Python match.',
                          matched=['Python'], gaps=[], unknowns=['Django depth'],
                          evidence=['Built Python APIs for two years.'])


@override_settings(OPENAI_API_KEY='test-only', JSEARCH_API_KEY='test-only', OPENAI_MODEL='gpt-5.4-mini')
class DiscoveryTests(TestCase):
    def setUp(self):
        self.profile = Profile.objects.create(pk=1, confirmed=True, version=1,
            skills='Python', experience='Built Python APIs for two years.')
        self.parameters = dict(query='Engineer', location='New York', country='us',
                               date_posted='month', remote=False)
        self.posting = persist_posting(normalize(raw_job()))

    def search(self):
        return enqueue_search(self.parameters)

    def test_search_only_needs_jsearch(self):
        self.profile.confirmed = False
        self.profile.save()
        with override_settings(JSEARCH_API_KEY=''):
            with self.assertRaisesMessage(ai.ServiceError, 'JSEARCH_API_KEY'):
                self.search()
        with override_settings(OPENAI_API_KEY=''):
            response = self.client.post(reverse('discovery:search'), self.parameters)
            run = Run.objects.get()
            self.assertRedirects(response, f'/discover/?run={run.pk}')
            self.assertEqual(run.profile_facts, {})
            with self.assertRaisesMessage(ai.ServiceError, 'Confirm'):
                enqueue_score(self.posting.pk)
            self.profile.confirmed = True
            self.profile.save()
            with self.assertRaisesMessage(ai.ServiceError, 'OPENAI_API_KEY'):
                enqueue_score(self.posting.pk)

    def test_score_snapshot_is_independent_of_search_and_later_edits(self):
        self.search()
        with self.assertRaisesMessage(ai.ServiceError, 'already'):
            self.search()
        run = enqueue_score(self.posting.pk)
        self.profile.skills = 'Go'
        self.profile.save()
        run.refresh_from_db()
        self.assertEqual(run.profile_facts, {'skills': 'Python', 'experience': self.profile.experience})

    def test_search_validation_does_not_enqueue(self):
        self.client.post(reverse('discovery:search'), {'query': 'Engineer', 'country': 'USA'})
        self.assertFalse(Run.objects.exists())
        self.assertEqual(self.client.get(reverse('discovery:search')).status_code, 405)

    @patch('discovery.ai.extract_profile', return_value={'skills': 'Python, Django',
           'experience': 'Built APIs.', 'target_roles': 'Backend Engineer'})
    def test_resume_draft_does_not_change_confirmed_facts_until_review(self, extract):
        response = self.client.post(reverse('discovery:profile'),
                                    {'action': 'extract', 'text': 'Python developer'})
        self.assertContains(response, 'Review résumé draft')
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.skills, 'Python')
        self.assertEqual(self.profile.version, 1)
        self.assertEqual(self.profile.draft['skills'], 'Python, Django')
        self.client.post(reverse('discovery:profile'), {'action': 'confirm', 'skills': 'Python, Django',
                         'experience': 'Built APIs.', 'target_roles': 'Backend Engineer', 'confirm': 'on'})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.skills, 'Python, Django')
        self.assertEqual(self.profile.version, 2)
        self.assertEqual(self.profile.draft, {})

    def test_manual_profile_requires_confirmation_and_skills(self):
        self.client.post(reverse('discovery:profile'), {'skills': 'Go'})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.skills, 'Python')
        self.client.post(reverse('discovery:profile'), {'skills': '', 'confirm': 'on'})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.version, 1)

    def test_unchanged_facts_and_preference_edits_keep_cached_scores_current(self):
        self.client.post(reverse('discovery:profile'), {
            'skills': self.profile.skills, 'experience': self.profile.experience,
            'preferred_location': 'Boston', 'remote': 'on', 'confirm': 'on'})
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.version, 1)
        self.assertEqual(self.profile.preferred_location, 'Boston')

    def test_extraction_failure_is_visible(self):
        with patch('discovery.ai.extract_profile', side_effect=ai.ServiceError('No API credits.')):
            response = self.client.post(reverse('discovery:profile'), {'action': 'extract', 'text': 'Résumé'})
        self.assertContains(response, 'No API credits.')
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.skills, 'Python')

    @patch('discovery.ai.assess', side_effect=lambda *args: match())
    @patch.object(JSearchProvider, 'pages', return_value=[[raw_job(), raw_job('job-2')]])
    def test_search_never_scores_and_individual_clicks_reuse_cache(self, pages, assess):
        run = self.search()
        call_command('discovery_worker', once=True, stdout=io.StringIO())
        run.refresh_from_db()
        self.assertEqual((run.state, run.processed, run.total), ('complete', 2, 2))
        assess.assert_not_called()
        second = Posting.objects.exclude(pk=self.posting.pk).get()
        url = reverse('discovery:rescore')
        for pk in (self.posting.pk, self.posting.pk, second.pk):
            response = self.client.post(url, {'posting': pk}, HTTP_X_RESULTS='1')
            self.assertEqual(response.json()['state'], 'queued')
        self.assertEqual(Run.objects.filter(kind='score').count(), 2)
        work_once()
        self.assertEqual(Assessment.objects.get().posting_id, self.posting.pk)
        self.assertEqual(Assessment.objects.get().score, 80)
        self.assertIsNone(enqueue_score(self.posting.pk))
        work_once()
        self.assertEqual(assess.call_count, 2)
        self.assertEqual(pages.call_count, 1)
        self.search()
        work_once()
        self.assertEqual(assess.call_count, 2)
        self.assertEqual(Posting.objects.count(), 2)
        self.assertEqual(scored_postings().first().current_score, 80)

    @patch('discovery.ai.assess', side_effect=lambda *args: match())
    def test_stale_scores_excluded_until_rescored(self, assess):
        enqueue_score(self.posting.pk)
        work_once()
        self.profile.version += 1
        self.profile.save()
        self.assertIsNone(scored_postings().get().current_score)
        response = self.client.get(reverse('discovery:list'), {'min_score': 1})
        self.assertEqual(len(response.context['page_obj']), 0)
        response = self.client.get(reverse('discovery:detail', args=[self.posting.pk]))
        self.assertContains(response, 'Fit assessment is stale')
        enqueue_score(self.posting.pk)
        work_once()
        self.assertEqual(Assessment.objects.count(), 2)
        self.assertEqual(scored_postings().get().current_score, 80)
        with override_settings(OPENAI_MODEL='different-model'):
            self.assertIsNone(scored_postings().get().current_score)
        self.posting.description = 'Different description'
        fields = normalize(raw_job())
        fields['description'] = 'Different description'
        fields['content_hash'] = 'new-content'
        persist_posting(fields)
        self.assertIsNone(scored_postings().get().current_score)

    @patch('discovery.ai.assess', side_effect=ai.ServiceError('Scoring failed'))
    @patch.object(JSearchProvider, 'pages', return_value=[[raw_job()]])
    def test_scoring_failure_preserves_jobs_and_retry_works(self, pages, assess):
        run = enqueue_score(self.posting.pk)
        work_once()
        run.refresh_from_db()
        self.assertEqual(run.state, 'failed')
        self.assertEqual(run.failed_count, 1)
        self.assertEqual(run.postings.count(), 1)
        self.assertIsNone(scored_postings().get().current_score)
        with patch('discovery.ai.assess', return_value=match()):
            response = self.client.post(reverse('discovery:rescore'), {'posting': self.posting.pk})
            self.assertEqual(response.status_code, 302)
            work_once()
        self.assertEqual(Run.objects.first().state, 'complete')
        self.assertEqual(Assessment.objects.count(), 1)

    @patch('discovery.ai.assess', side_effect=lambda *args: match())
    def test_later_page_failure_preserves_first_page_without_scoring(self, assess):
        def pages(parameters):
            yield [raw_job()]
            raise ai.ServiceError('Provider unavailable.')
        with patch.object(JSearchProvider, 'pages', side_effect=pages):
            run = self.search()
            work_once()
        run.refresh_from_db()
        self.assertEqual(run.state, 'failed')
        self.assertIn('Provider unavailable.', run.message)
        self.assertEqual(run.postings.count(), 1)
        assess.assert_not_called()

    @patch('discovery.ai.assess')
    def test_missing_description_is_not_scored(self, assess):
        self.posting.description = ''
        self.posting.save()
        with self.assertRaisesMessage(ai.ServiceError, 'No description'):
            enqueue_score(self.posting.pk)
        assess.assert_not_called()

    def test_stopped_worker_becomes_retryable_and_progress_is_safe(self):
        run = self.search()
        Run.objects.filter(pk=run.pk).update(state='running', heartbeat_at=timezone.now() - timedelta(minutes=6))
        response = self.client.get(reverse('discovery:progress', args=[run.pk]))
        self.assertEqual(response.json()['state'], 'failed')
        self.assertNotIn('profile_facts', response.json())
        self.assertNotIn('parameters', response.json())

    @patch('discovery.services.JSearchProvider.pages', side_effect=RuntimeError('secret text'))
    def test_unexpected_worker_failure_does_not_leak_exception(self, pages):
        run = self.search()
        work_once()
        run.refresh_from_db()
        self.assertEqual(run.state, 'failed')
        self.assertNotIn('secret', run.message)

    def test_save_copies_fields_as_saved_and_is_idempotent(self):
        url = reverse('discovery:save', args=[self.posting.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        response = self.client.post(url)
        application = Application.objects.get()
        self.assertRedirects(response, application.get_absolute_url())
        self.assertEqual(application.status, 'saved')
        for field in ['company', 'role', 'location', 'description']:
            self.assertEqual(getattr(application, field), getattr(self.posting, field))
        self.assertEqual(application.job_url, self.posting.url)
        self.client.post(url)
        self.assertEqual(Application.objects.count(), 1)
        self.assertContains(self.client.get(reverse('discovery:detail', args=[self.posting.pk])), 'View saved application')

    def test_save_reuses_existing_application_without_resetting_status(self):
        application = Application.objects.create(company='Existing', role='Engineer',
            job_url='https://jobs.example.com/job-1?utm_source=other#top', status='interviewing', notes='Keep me')
        self.assertEqual(save_posting(self.posting.pk).pk, application.pk)
        application.refresh_from_db()
        self.assertEqual(application.status, 'interviewing')
        self.assertEqual(application.notes, 'Keep me')
        self.assertEqual(Application.objects.count(), 1)

    def test_dedup_does_not_merge_distinct_openings_with_same_title(self):
        same = raw_job('alias')
        same['job_apply_link'] = 'https://jobs.example.com/job-1?utm_source=other'
        self.assertEqual(persist_posting(normalize(same)).pk, self.posting.pk)
        other = persist_posting(normalize(raw_job('job-2')))
        self.assertNotEqual(other.pk, self.posting.pk)
        run = self.search()
        self.assertNotEqual(assessment_key(run, other), assessment_key(run, self.posting))

    def test_filters_invalid_filters_and_detail_escaping(self):
        self.posting.description = '<script>alert(1)</script>'
        self.posting.save()
        response = self.client.get(reverse('discovery:detail', args=[self.posting.pk]))
        self.assertContains(response, '&lt;script&gt;')
        self.assertNotContains(response, '<script>')
        good = {'q': 'Python', 'company': 'Example', 'publisher': 'LinkedIn', 'location': 'New York',
                'work_style': 'remote', 'employment_type': 'FULLTIME', 'saved': 'no'}
        self.assertEqual(len(self.client.get(reverse('discovery:list'), good).context['page_obj']), 1)
        for filters in [{'min_score': 'bad'}, {'min_score': 101}, {'age': 7}, {'saved': 'yes'}, {'company': 'Other'}]:
            with self.subTest(filters=filters):
                self.assertEqual(len(self.client.get(reverse('discovery:list'), filters).context['page_obj']), 0)
        response = self.client.get(reverse('discovery:list'), {'min_score': 'bad'})
        self.assertContains(response, 'Enter a whole number.')

    def test_bulk_scoring_is_disabled(self):
        self.assertEqual(self.client.post(reverse('discovery:rescore')).status_code, 400)
        self.assertFalse(Run.objects.exists())


class ResumeAndProviderTests(TestCase):
    def test_resume_validation_and_plain_text_formats(self):
        for filename in ['resume.exe', 'resume.zip']:
            form = ResumeForm({}, {'file': SimpleUploadedFile(filename, b'example')})
            self.assertFalse(form.is_valid())
        self.assertFalse(ResumeForm({}).is_valid())
        self.assertFalse(ResumeForm({'text': 'Hello'}, {'file': SimpleUploadedFile('r.txt', b'Hello')}).is_valid())
        self.assertEqual(resume_text(SimpleUploadedFile('r.txt', 'Python résumé'.encode())), 'Python résumé')
        text = resume_text(SimpleUploadedFile('r.html', b'<style>hide</style><h1>Python</h1><script>bad()</script><p>Django</p>'))
        self.assertIn('Python', text)
        self.assertIn('Django', text)
        self.assertNotIn('bad()', text)
        self.assertNotIn('hide', text)
        with self.assertRaises(ai.ServiceError):
            resume_text(SimpleUploadedFile('r.pdf', b'not a PDF'))
        with self.assertRaises(ai.ServiceError):
            resume_text(SimpleUploadedFile('r.docx', b'not a DOCX'))

    def test_scanned_pdf_prompts_for_text(self):
        from pypdf import PdfWriter
        output = io.BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=300, height=300)
        writer.write(output)
        with self.assertRaisesMessage(ai.ServiceError, 'scanned PDFs'):
            resume_text(SimpleUploadedFile('scanned.pdf', output.getvalue()))

    def test_docx_extracts_paragraphs_and_tables(self):
        from docx import Document
        document = Document()
        document.add_paragraph('Python developer')
        document.add_table(rows=1, cols=1).cell(0, 0).text = 'Built Django APIs'
        output = io.BytesIO()
        document.save(output)
        text = resume_text(SimpleUploadedFile('r.docx', output.getvalue()))
        self.assertIn('Python developer', text)
        self.assertIn('Built Django APIs', text)

    def test_normalization_handles_missing_fields_and_unsafe_links(self):
        self.assertIsNone(normalize({}))
        raw = raw_job()
        raw.update(job_apply_link='javascript:alert(1)', job_is_remote=False,
                   job_posted_at_datetime_utc='not-a-date', apply_options=[{'apply_link': 'data:text/html,bad'}])
        result = normalize(raw)
        self.assertEqual(result['url'], '')
        self.assertEqual(result['work_style'], '')
        self.assertIsNone(result['posted_at'])
        self.assertEqual(result['source_links'], [])
        self.assertEqual(canonical_url('https://EXAMPLE.com/job/?utm_campaign=a&id=2#top'), 'https://example.com/job?id=2')

    @override_settings(JSEARCH_API_KEY='test-only')
    @patch('discovery.providers.urlopen')
    def test_provider_cursor_pagination_is_capped_at_30(self, urlopen):
        context = MagicMock()
        context.__enter__.return_value.read.return_value = json.dumps({
            'status': 'OK', 'data': {'jobs': [raw_job(str(i)) for i in range(15)], 'cursor': 'cursor-a'}}).encode()
        urlopen.return_value = context
        pages = list(JSearchProvider().pages(dict(query='Python', location='NY', country='us', date_posted='month')))
        # Repeated cursor stops pagination, and each page is bounded to ten jobs.
        self.assertEqual(len(pages), 2)
        self.assertTrue(all(len(page) == 10 for page in pages))
        self.assertIn('cursor=cursor-a', urlopen.call_args.args[0].full_url)
        self.assertEqual(urlopen.call_args.args[0].get_header('X-api-key'), 'test-only')

    @override_settings(JSEARCH_API_KEY='test-only')
    @patch('discovery.providers.urlopen')
    def test_provider_rejects_quota_errors_and_malformed_payload(self, urlopen):
        urlopen.side_effect = HTTPError('https://example.com', 429, 'quota', {}, None)
        with self.assertRaisesMessage(ai.ServiceError, 'quota'):
            JSearchProvider()._request(MagicMock())
        self.assertEqual(urlopen.call_count, 1)
        urlopen.side_effect = None
        context = MagicMock()
        context.__enter__.return_value.read.return_value = b'not JSON'
        urlopen.return_value = context
        with self.assertRaisesMessage(ai.ServiceError, 'unreadable'):
            JSearchProvider()._request(MagicMock())

    @patch('discovery.providers.time.sleep')
    @patch('discovery.providers.urlopen', side_effect=URLError('offline'))
    def test_provider_connection_retries_are_bounded(self, urlopen, sleep):
        with self.assertRaisesMessage(ai.ServiceError, 'connection'):
            JSearchProvider()._request(MagicMock())
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_called_once_with(1)

    @override_settings(JSEARCH_API_KEY='test-only')
    @patch.object(JSearchProvider, '_request')
    def test_provider_fetches_no_more_than_three_pages(self, request):
        request.side_effect = [
            {'status': 'OK', 'data': {'jobs': [raw_job(str(i)) for i in range(10)], 'cursor': f'page-{page}'}}
            for page in range(4)]
        pages = list(JSearchProvider().pages(dict(query='Python', location='NY', country='us', date_posted='month')))
        self.assertEqual(sum(len(page) for page in pages), 30)
        self.assertEqual(request.call_count, 3)

    @override_settings(OPENAI_API_KEY='test-only', OPENAI_MODEL='gpt-5.4-mini')
    @patch('discovery.ai.OpenAI')
    def test_ai_structured_response_disables_storage_and_handles_refusal(self, client):
        response = client.return_value.responses.parse
        response.return_value = SimpleNamespace(status='completed', output_parsed=match())
        result = ai.structured_response(ai.MatchResult, 'Instructions', {'job': 'untrusted'}, purpose='score')
        self.assertEqual(result.skills_points, 95)
        self.assertFalse(response.call_args.kwargs['store'])
        self.assertNotIn('tools', response.call_args.kwargs)
        self.assertEqual(response.call_args.kwargs['text_format'], ai.MatchResult)
        response.return_value = SimpleNamespace(status='completed', output_parsed=None)
        with self.assertRaises(ai.ServiceError):
            ai.structured_response(ai.MatchResult, 'Instructions', {}, purpose='score')
        with self.assertRaises(ValidationError):
            ai.MatchResult(**(match().model_dump() | {'skills_points': 101}))
        with self.assertRaises(ValidationError):
            ai.MatchResult(**(match().model_dump() | {'skills_points': True}))


class ConcurrentSaveTests(SimpleTestCase):
    def test_simultaneous_saves_use_one_application_in_file_backed_sqlite(self):
        # Shared-memory SQLite returns SQLITE_LOCKED without waiting; use a real
        # temporary database to exercise the same locking behavior as the app.
        import subprocess
        import sys
        import tempfile
        script = '''
import os, sys, json, threading
from concurrent.futures import ThreadPoolExecutor
os.environ['DJANGO_SETTINGS_MODULE'] = 'config.settings'
from django.conf import settings
settings.DATABASES['default']['NAME'] = sys.argv[1]
import django
django.setup()
from django.core.management import call_command
from django.db import connections
from discovery.models import Profile, Posting
from discovery.services import save_posting
from applications.models import Application
call_command('migrate', verbosity=0)
Profile.objects.create(pk=1)
fields = dict(company='Example', role='Engineer', url='https://jobs.example.com/1',
              canonical_url='https://jobs.example.com/1', content_hash='same')
first = Posting.objects.create(provider_id='a', **fields)
second = Posting.objects.create(provider_id='b', **fields)
barrier = threading.Barrier(2)
def save(pk):
    barrier.wait()
    try:
        return save_posting(pk).pk
    finally:
        connections.close_all()
with ThreadPoolExecutor(max_workers=2) as executor:
    ids = list(executor.map(save, [first.pk, second.pk]))
print(json.dumps({'ids': ids, 'count': Application.objects.count()}))
connections.close_all()
'''
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, '-c', script, directory + '/test.sqlite3'],
                                    cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['ids'][0], data['ids'][1])


@override_settings(OPENAI_API_KEY='test-only', OPENAI_MODEL='gpt-5.4-mini')
class OpenAIErrorTests(TestCase):
    @patch('discovery.ai.OpenAI')
    def test_provider_errors_show_specific_safe_messages(self, client):
        import httpx
        from openai import APIStatusError, APIConnectionError, APITimeoutError
        request = httpx.Request('POST', 'https://api.openai.com/v1/responses')
        cases = [(404, 'model_not_found', 'configured OpenAI model'),
                 (401, 'invalid_api_key', 'rejected the API key'),
                 (403, 'permission_denied', 'permission'),
                 (429, 'insufficient_quota', 'credits or quota'),
                 (429, 'project_spend_limit_exceeded', 'spending or usage limit'),
                 (429, 'rate_limit_exceeded', 'rate limit'),
                 (500, 'server_error', 'temporarily unavailable'),
                 (400, 'invalid_json_schema', 'request format')]
        for status, code, expected in cases:
            error = APIStatusError('private-key-and-resume',
                response=httpx.Response(status, request=request),
                body={'code': code, 'message': 'private-key-and-resume'})
            with self.subTest(status=status, code=code):
                client.return_value.responses.parse.side_effect = error
                with self.assertRaises(ai.ServiceError) as caught:
                    ai.structured_response(ai.MatchResult, 'Assess', {}, purpose='score')
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn('private-key-and-resume', str(caught.exception))
        for error, expected in [(APITimeoutError(request=request), 'timed out'),
                                (APIConnectionError(request=request), 'Could not connect')]:
            client.return_value.responses.parse.side_effect = error
            with self.assertRaises(ai.ServiceError) as caught:
                ai.structured_response(ai.MatchResult, 'Assess', {}, purpose='score')
            self.assertIn(expected, str(caught.exception))
