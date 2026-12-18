import logging
from datetime import timedelta
from functools import wraps
from django.conf import settings
from django.db import transaction
from django.db.models import F, Q, OuterRef, Subquery, Exists
from django.utils import timezone
from . import ai
from .models import Profile, Posting, Assessment, Run, ScoringSettings, PostingSource
from .providers import JSearchProvider, normalize
from .utils import canonical_url, content_hash, describe_error, digest
from applications.models import Application

logger = logging.getLogger(__name__)


def profile_facts(profile):
    # Preferences and contact details are deliberately excluded from fit scoring.
    return {'skills': profile.skills, 'experience': profile.experience}


def scoring_settings():
    return ScoringSettings.objects.filter(pk=1).first() or ScoringSettings(prompt=ai.DEFAULT_PROMPT)


def current_assessments():
    options = scoring_settings()
    versions = [ai.scoring_snapshot(options)['version']]
    if options.prompt == ai.DEFAULT_PROMPT and options.skills_weight == 70:
        versions.append(ai.LEGACY_RUBRIC)
    profile, _ = Profile.objects.get_or_create(pk=1)
    return Assessment.objects.filter(
        posting_id=OuterRef('pk'), profile_version=profile.version,
        content_hash=OuterRef('content_hash'), model=settings.OPENAI_MODEL, rubric__in=versions,
    ).order_by('-pk')


def scored_postings():
    current = current_assessments()
    latest = Run.objects.filter(kind='score', postings=OuterRef('pk')).order_by('-pk')
    return Posting.objects.select_related('application').annotate(
        score_state=Subquery(latest.values('state')[:1]),
        score_message=Subquery(latest.values('message')[:1]),
        current_score=Subquery(current.values('score')[:1]),
        assessment_id=Subquery(current.values('pk')[:1]),
        has_assessment=Exists(Assessment.objects.filter(posting_id=OuterRef('pk'))),
    ).order_by(F('current_score').desc(nulls_last=True), '-retrieved_at', '-pk')


def serialized_profile_write(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        Profile.objects.get_or_create(pk=1)
        with transaction.atomic():
            # The first statement in the transaction is a write, avoiding SQLite
            # read-to-write lock upgrades when two requests arrive together.
            Profile.objects.filter(pk=1).update(version=F('version'))
            return function(*args, **kwargs)
    return wrapped


ACTIVE = [Run.State.QUEUED, Run.State.RUNNING]


@serialized_profile_write
def enqueue_search(parameters):
    if not settings.JSEARCH_API_KEY:
        raise ai.ServiceError('Set JSEARCH_API_KEY before finding jobs.')
    if Run.objects.filter(kind='search', state__in=ACTIVE).exists():
        raise ai.ServiceError('A search is already in progress.')
    return Run.objects.create(kind='search', parameters=parameters, profile_version=0, model='')


@serialized_profile_write
def enqueue_score(pk):
    profile = Profile.objects.get(pk=1)
    if not profile.confirmed:
        raise ai.ServiceError('Confirm your profile before scoring jobs.')
    if not settings.OPENAI_API_KEY:
        raise ai.ServiceError('Set OPENAI_API_KEY before starting AI scoring.')
    posting = scored_postings().get(pk=pk)
    if not posting.description.strip():
        raise ai.ServiceError('No description available.')
    if posting.assessment_id:
        return None
    scoring = ai.scoring_snapshot(scoring_settings())
    pending = Run.objects.filter(kind='score', postings=posting, state__in=ACTIVE)
    for run in pending:
        if (run.profile_version, run.model, run.scoring) == (profile.version, settings.OPENAI_MODEL, scoring):
            return run
    # Outdated queued requests would pay for a score that is already stale.
    pending.filter(state=Run.State.QUEUED).update(
        state=Run.State.CANCELLED, finished_at=timezone.now(), message='Replaced by a newer request.')
    run = Run.objects.create(kind='score', total=1, model=settings.OPENAI_MODEL,
                             profile_version=profile.version, profile_facts=profile_facts(profile),
                             scoring=scoring)
    run.postings.add(posting)
    return run


def cancel_search(pk):
    # Conditional update: a search the worker has already claimed is left alone.
    return Run.objects.filter(pk=pk, kind='search', state=Run.State.QUEUED).update(
        state=Run.State.CANCELLED, finished_at=timezone.now(), message='Search cancelled.') == 1


@serialized_profile_write
def save_posting(posting_pk):
    posting = Posting.objects.get(pk=posting_pk)
    if posting.application_id:
        return posting.application
    existing = None
    if posting.canonical_url:
        linked = Posting.objects.filter(canonical_url=posting.canonical_url,
                                        application__isnull=False).select_related('application').first()
        if linked:
            existing = linked.application
        else:
            for application in Application.objects.exclude(job_url='').order_by('pk').iterator():
                if canonical_url(application.job_url) == posting.canonical_url:
                    existing = application
                    break
    application = existing or Application.objects.create(
        company=posting.company, role=posting.role, job_url=posting.url,
        location=posting.location, description=posting.description, status=Application.Status.SAVED,
    )
    Posting.objects.filter(pk=posting.pk).update(application=application)
    if posting.canonical_url:
        Posting.objects.filter(canonical_url=posting.canonical_url, application__isnull=True).update(application=application)
    return application


@serialized_profile_write
def save_postings(pks):
    for pk in pks:
        save_posting(pk)


@serialized_profile_write
def set_disposition(pks, disposition):
    Posting.objects.filter(pk__in=pks).update(disposition=disposition)
    if disposition == Posting.Disposition.REMOVED:
        # Do not pay to score a job the user has rejected; a running request is left alone.
        Run.objects.filter(kind='score', state=Run.State.QUEUED, postings__in=pks).update(
            state=Run.State.CANCELLED, finished_at=timezone.now(), message='Job removed.')


def expire_interrupted_runs():
    return Run.objects.filter(state=Run.State.RUNNING,
        heartbeat_at__lt=timezone.now() - timedelta(minutes=5)).update(
            state=Run.State.FAILED, finished_at=timezone.now(),
            message='Worker stopped or timed out. Fetched jobs are preserved; retry this run.')


def heartbeat(run, **updates):
    updates['heartbeat_at'] = timezone.now()
    Run.objects.filter(pk=run.pk, state=Run.State.RUNNING).update(**updates)


def persist_posting(fields):
    criteria = Q(provider_id=fields['provider_id'])
    if fields['canonical_url']:
        criteria |= Q(canonical_url=fields['canonical_url'])
    posting = Posting.objects.filter(criteria).order_by('pk').first()
    names = {fields['publisher'], *(link['publisher'] for link in fields['source_links'])}
    if posting:
        fields.pop('provider_id')
        # A sparse refresh must not erase details collected earlier.
        for name in ('description', 'url', 'canonical_url'):
            fields[name] = fields[name] or getattr(posting, name)
        fields['content_hash'] = content_hash(fields['role'], fields['description'])
        links = posting.source_links + fields['source_links']
        if posting.url and posting.url != fields['url']:
            links.append({'publisher': posting.publisher or 'Source', 'url': posting.url})
        fields['source_links'] = list({item['url']: item for item in links}.values())[-60:]
        for name, value in fields.items():
            setattr(posting, name, value)
        # A concurrent save may have linked the application during retrieval.
        posting.save(update_fields=[*fields, 'retrieved_at'])
    else:
        posting = Posting.objects.create(**fields)
    PostingSource.objects.bulk_create(
        [PostingSource(posting=posting, publisher=name, last_seen=posting.retrieved_at)
         for name in names - {'', 'Source'}],
        update_conflicts=True, unique_fields=['posting', 'publisher'], update_fields=['last_seen'],
    )
    return posting


def assessment_key(run, posting):
    return digest([posting.pk, run.profile_version, run.profile_facts, posting.content_hash,
                   run.model, run.scoring])


def fetch_jobs(run):
    for page in JSearchProvider().pages(run.parameters):
        for raw in page:
            fields = normalize(raw)
            if fields:
                run.postings.add(persist_posting(fields))
        count = run.postings.count()
        heartbeat(run, total=count, processed=count)
    return f'Found {run.postings.count()} unique jobs.'


def score_job(run):
    posting = run.postings.get()
    if not posting.description.strip():
        raise ai.ServiceError('No description available.')
    key = assessment_key(run, posting)
    if not Assessment.objects.filter(cache_key=key).exists():
        result = ai.assess(run.profile_facts, posting, run.model, run.scoring)
        result = ai.MatchResult.model_validate(result.model_dump())
        weighted = (result.skills_points * run.scoring['skills_weight'] +
                    result.experience_points * run.scoring['experience_weight'])
        Assessment.objects.create(
            posting=posting, cache_key=key, profile_version=run.profile_version,
            content_hash=posting.content_hash, model=run.model, rubric=run.scoring['version'],
            scoring=run.scoring, score=(weighted + 50) // 100, **result.model_dump())
    return 'Assessment complete.'


def process_run(run):
    try:
        if run.kind == 'search':
            message = fetch_jobs(run)
        elif run.kind == 'score':
            message = score_job(run)
        else:
            raise ai.ServiceError('Select a single job to score.')
    except ai.ServiceError as exc:
        heartbeat(run, state=Run.State.FAILED, finished_at=timezone.now(),
                  failed_count=1, message=str(exc))
    except Exception as exc:
        logger.error('Run %s (%s) failed: %s', run.pk, run.kind, describe_error(exc))
        heartbeat(run, state=Run.State.FAILED, finished_at=timezone.now(),
                  message='Processing stopped unexpectedly. Fetched jobs are preserved. Retry when ready.')
    else:
        heartbeat(run, state=Run.State.COMPLETE, processed=run.postings.count(),
                  message=message, finished_at=timezone.now())


def work_once():
    expire_interrupted_runs()
    run = Run.objects.filter(state=Run.State.QUEUED).order_by('pk').first()
    if not run:
        return False
    if Run.objects.filter(pk=run.pk, state=Run.State.QUEUED).update(
            state=Run.State.RUNNING, heartbeat_at=timezone.now()) != 1:
        return False
    process_run(run)
    return True
