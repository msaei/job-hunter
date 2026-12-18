import re
from datetime import timedelta
from django.conf import settings
from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Max, Q
from django.db.models.functions import Lower
from django.http import JsonResponse, QueryDict
from django.urls import reverse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST, require_GET, require_http_methods
from . import ai
from .forms import ProfileForm, ResumeForm, SearchForm, FilterForm, ScoringForm
from .models import Profile, Posting, Run, Assessment, ScoringSettings, PostingSource
from .resumes import resume_text
from .services import (ACTIVE, cancel_search, enqueue_search, enqueue_score, save_posting, save_postings,
                       scored_postings, set_disposition,
                       expire_interrupted_runs, scoring_settings)


@require_http_methods(['GET', 'POST'])
def profile(request):
    person, _ = Profile.objects.get_or_create(pk=1)
    resume_form = ResumeForm()
    initial = person.draft or None
    form = ProfileForm(instance=person, initial=initial)
    if request.method == 'POST':
        if request.POST.get('action') == 'discard':
            Profile.objects.filter(pk=1).update(draft={})
            messages.success(request, 'Draft discarded. Your profile is unchanged.')
            return redirect('discovery:profile')
        if request.POST.get('action') == 'extract':
            resume_form = ResumeForm(request.POST, request.FILES)
            if resume_form.is_valid():
                try:
                    text = resume_form.cleaned_data['text'] or resume_text(resume_form.cleaned_data['file'])
                    draft = ai.extract_profile(text)
                    Profile.objects.filter(pk=1).update(draft=draft)
                    person.refresh_from_db()
                    form = ProfileForm(instance=person, initial=draft)
                    messages.success(request, 'Draft extracted. Review every field and confirm before using it for matching.')
                except ai.ServiceError as exc:
                    resume_form.add_error(None, str(exc))
        else:
            form = ProfileForm(request.POST, instance=person)
            if form.is_valid():
                with transaction.atomic():
                    # A write before the read serializes concurrent profile confirmations.
                    Profile.objects.filter(pk=1).update(version=F('version'))
                    current = Profile.objects.get(pk=1)
                    changed = (not current.confirmed or current.skills != form.cleaned_data['skills'] or
                               current.experience != form.cleaned_data['experience'])
                    Profile.objects.filter(pk=1).update(
                        **{key: form.cleaned_data[key] for key in form.Meta.fields}, confirmed=True, draft={},
                        version=current.version + int(changed))
                messages.success(request, 'Profile confirmed. ' + (
                    'Older scores are now stale; select individual jobs to update them.' if changed else 'Existing scores remain current.'))
                return redirect('discovery:profile')
    return render(request, 'discovery/profile.html', {
        'form': form, 'resume_form': resume_form, 'profile': person, 'has_draft': bool(person.draft),
        'openai_configured': bool(settings.OPENAI_API_KEY),
    })


def filter_jobs(jobs, data):
    for term in re.findall(r'"[^"]+"|[^"\s]+', data['q']):
        term = term.strip('"')
        jobs = jobs.filter(Q(role__icontains=term) | Q(description__icontains=term))
    for field in ['role', 'company', 'location']:
        if data[field]:
            jobs = jobs.filter(**{field + '__icontains': data[field]})
    if data['publisher']:
        jobs = jobs.filter(sources__publisher=data['publisher'])
    if data['min_score'] is not None:
        jobs = jobs.filter(current_score__gte=data['min_score'])
    if data['work_style']:
        jobs = jobs.filter(work_style='' if data['work_style'] == 'unknown' else data['work_style'])
    if data['employment_type']:
        pattern = {'FULLTIME': r'full[ -]?time', 'PARTTIME': r'part[ -]?time',
                   'CONTRACTOR': 'contract', 'INTERN': 'intern'}[data['employment_type']]
        jobs = jobs.filter(employment_type__iregex=pattern)
    if data['saved']:
        jobs = jobs.filter(application__isnull=data['saved'] == 'no')
    if data['age'] == 'custom':
        if data['start']:
            jobs = jobs.filter(posted_at__date__gte=data['start'])
        if data['end']:
            jobs = jobs.filter(posted_at__date__lte=data['end'])
    elif data['age']:
        jobs = jobs.filter(posted_at__gte=timezone.now() - timedelta(days=int(data['age'])))
    if data['assessment'] == 'scored':
        jobs = jobs.filter(current_score__isnull=False)
    elif data['assessment']:
        jobs = jobs.filter(current_score__isnull=True, has_assessment=data['assessment'] == 'stale')
    order = {'score': F('current_score').desc(nulls_last=True), 'role': Lower('role'),
             'company': Lower('company'), '': F('posted_at').desc(nulls_last=True)}
    return jobs.order_by(order[data['sort']], '-retrieved_at', '-pk')


def score_context():
    return {'profile': Profile.objects.filter(pk=1).first(),
            'openai_configured': bool(settings.OPENAI_API_KEY)}


@require_GET
def listing(request):
    expire_interrupted_runs()
    context = score_context()
    person = context['profile']
    searches = Run.objects.filter(kind='search')
    form = FilterForm(request.GET, publishers=PostingSource.objects.order_by('publisher')
                      .values_list('publisher', flat=True).distinct())
    valid = form.is_valid()
    data = form.cleaned_data
    selected = None
    show = data.get('show', '')
    if data.get('scope') != 'all' and not show:
        selected = get_object_or_404(searches, pk=data['run']) if data.get('run') else searches.first()
    jobs = scored_postings().filter(disposition=show).prefetch_related('sources')
    if selected:
        jobs = jobs.filter(runs=selected)
    jobs = filter_jobs(jobs, data) if valid else jobs.none()
    params = request.GET.copy()
    params.pop('page', None)
    initial = selected.parameters.copy() if selected else {}
    if initial.get('remote'):
        initial['work_style'] = 'remote'
    if not initial and person:
        initial = {'location': person.preferred_location, 'work_style': 'remote' if person.remote else ''}
    # Offer individual searches without changing the saved query or using extra credits.
    roles = initial.get('query') or (person.target_roles if person else '')
    titles = [item.strip() for item in re.split(r'[,;\n]', roles) if item.strip()]
    places = [item.strip() for item in initial.get('location', '').split(',') if item.strip()]
    chips = []
    for field in form.visible_fields():
        if field.name == 'sort' or (field.name in ('start', 'end') and data.get('age') != 'custom'):
            continue
        value = field.value()
        if value:
            choices = dict(getattr(field.field, 'choices', []))
            chips.append((field.label, choices.get(value, value)))
    context.update(
        suggested_roles=titles if len(titles) > 1 else [],
        suggested_locations=places if len(places) > 2 else [],
        filter_form=form, search_form=SearchForm(initial=initial, auto_id='search_%s'),
        companies=Posting.objects.order_by('company').values_list('company', flat=True).distinct(),
        page_obj=Paginator(jobs, 25).get_page(request.GET.get('page')), chips=chips,
        filter_query=params.urlencode(), selected_run=selected, recent_runs=searches.defer('profile_facts'),
        active_search=searches.filter(state__in=ACTIVE).first(),
        jsearch_configured=bool(settings.JSEARCH_API_KEY), show=show,
        hidden_count=selected.postings.exclude(disposition='').count() if selected else 0,
    )
    context['refresh_choices'] = request.headers.get('X-Results') == 'search'
    template = 'results' if request.headers.get('X-Results') else 'list'
    return render(request, f'discovery/{template}.html', context)


@require_POST
def search(request):
    form = SearchForm(request.POST)
    if not form.is_valid():
        messages.error(request, 'Search was not started. ' + ' '.join(
            f'{field}: {", ".join(errors)}' for field, errors in form.errors.items()))
        return redirect('discovery:list')
    return start_search(request, form.cleaned_data)


def start_search(request, parameters):
    try:
        run = enqueue_search(parameters)
    except ai.ServiceError as exc:
        messages.error(request, str(exc))
        return redirect('discovery:list')
    return redirect(reverse('discovery:list', query={'run': run.pk}))


def list_url(request):
    query = request.POST.get('filters') or request.GET.get('filters', '')
    return reverse('discovery:list', query=QueryDict(query))


@require_GET
def detail(request, pk):
    expire_interrupted_runs()
    posting = get_object_or_404(scored_postings(), pk=pk)
    assessment = Assessment.objects.filter(pk=posting.assessment_id).first()
    template = 'assessment' if request.headers.get('X-Results') else 'detail'
    return render(request, f'discovery/{template}.html', {
        **score_context(), 'posting': posting, 'assessment': assessment, 'back_url': list_url(request),
        'previous': posting.assessments.exclude(pk=posting.assessment_id).order_by('-created_at'),
    })


@require_POST
def save(request, pk):
    get_object_or_404(Posting, pk=pk)
    return redirect(save_posting(pk))


BULK_ACTIONS = {
    'remove': (Posting.Disposition.REMOVED, 'removed'),
    'archive': (Posting.Disposition.ARCHIVED, 'archived'),
    'restore': (Posting.Disposition.ACTIVE, 'restored'),
    'save': (None, 'saved to applications'),
}
BULK_LIMIT = 25  # One page of results.


@require_POST
def bulk(request):
    # A row's remove button acts on that row only, whatever else is ticked.
    single = request.POST.get('remove')
    action = 'remove' if single else request.POST.get('action')
    ids = {single} if single else set(request.POST.getlist('posting'))
    error = ''
    if action not in BULK_ACTIONS:
        error = 'Choose an action.'
    elif not 1 <= len(ids) <= BULK_LIMIT:
        error = f'Select between 1 and {BULK_LIMIT} jobs.'
    elif not all(re.fullmatch(r'[0-9]{1,18}', pk) for pk in ids):
        error = 'Choose valid jobs.'
    else:
        roles = dict(Posting.objects.filter(pk__in=ids).order_by('pk').values_list('pk', 'role'))
        if len(roles) != len({int(pk) for pk in ids}):
            error = 'Some jobs no longer exist. Reload and try again.'
    if error:
        if request.headers.get('X-Results'):
            return JsonResponse({'error': error}, status=400)
        messages.error(request, error)
        return redirect(list_url(request))
    disposition, done = BULK_ACTIONS[action]
    if action == 'save':
        save_postings(list(roles))
    else:
        set_disposition(list(roles), disposition)
    subject = f'“{next(iter(roles.values()))}”' if len(roles) == 1 else f'{len(roles)} jobs'
    message = f'{subject} {done}.'
    if request.headers.get('X-Results'):
        return JsonResponse({'message': message, 'ids': list(roles)})
    messages.success(request, message)
    return redirect(list_url(request))


@require_POST
def rescore(request):
    pk = request.POST.get('posting', '')
    if not re.fullmatch(r'[0-9]{1,18}', pk):
        return JsonResponse({'error': 'Choose one job to score.'}, status=400)
    get_object_or_404(Posting, pk=pk)
    try:
        run = enqueue_score(pk)
    except ai.ServiceError as exc:
        if request.headers.get('X-Results'):
            return JsonResponse({'error': str(exc)}, status=400)
        messages.error(request, str(exc))
    else:
        if request.headers.get('X-Results'):
            return JsonResponse({'state': run.state if run else 'complete'})
    return redirect('discovery:detail', pk=pk)


@require_POST
def retry(request, pk):
    previous = get_object_or_404(Run, pk=pk, kind='search',
                                 state__in=[Run.State.FAILED, Run.State.CANCELLED])
    return start_search(request, previous.parameters)


@require_POST
def cancel(request, pk):
    get_object_or_404(Run, pk=pk, kind='search')
    if cancel_search(pk):
        messages.success(request, 'Search cancelled.')
    else:
        messages.error(request, 'This search has already started or finished.')
    return redirect(reverse('discovery:list', query={'run': pk}))


@require_GET
def progress(request, pk):
    expire_interrupted_runs()
    run = get_object_or_404(Run, pk=pk)
    return JsonResponse({'kind': run.kind, 'state': run.state, 'label': run.get_state_display(),
                         'processed': run.processed, 'total': run.total,
                         'failed_count': run.failed_count, 'message': run.message})


@require_http_methods(['GET', 'POST'])
def preferences(request):
    options = scoring_settings()
    action = request.POST.get('action')
    if request.method == 'POST' and action == 'restore':
        ScoringSettings.objects.filter(pk=1).delete()
        messages.success(request, 'Default scoring settings restored.')
        return redirect('discovery:settings')
    form = ScoringForm(request.POST if request.method == 'POST' else None, initial={
        'prompt': options.prompt, 'skills_weight': options.skills_weight,
        'experience_weight': options.experience_weight})
    if form.is_bound and form.is_valid():
        options.prompt = form.cleaned_data['prompt']
        options.skills_weight = form.cleaned_data['skills_weight']
        if action == 'save':
            ScoringSettings.objects.update_or_create(pk=1, defaults={
                'prompt': options.prompt, 'skills_weight': options.skills_weight})
            messages.success(request, 'Scoring settings saved. Scores with different settings are now stale.')
            return redirect('discovery:settings')
    sources = PostingSource.objects.values('publisher').annotate(
        count=Count('posting', distinct=True), latest=Max('last_seen')).order_by('-count', 'publisher')
    return render(request, 'discovery/settings.html', {
        'form': form, 'preview': ai.scoring_snapshot(options), 'preview_open': action == 'preview',
        'model': settings.OPENAI_MODEL, 'sources': sources, 'fixed_rules': ai.OUTPUT_RULES + ai.DOCUMENT_RULES,
        'usage': ai.usage_today(), 'daily_limit': settings.AI_DAILY_CALL_LIMIT,
        'configured': bool(settings.JSEARCH_API_KEY), 'ai_configured': bool(settings.OPENAI_API_KEY),
    })
