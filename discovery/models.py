from django.db import models


class Profile(models.Model):
    # One personal profile; a fixed primary key also serializes application saves.
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    skills = models.TextField(blank=True)
    experience = models.TextField(blank=True)
    target_roles = models.CharField(max_length=500, blank=True)
    preferred_location = models.CharField(max_length=200, blank=True)
    remote = models.BooleanField(default=False)
    draft = models.JSONField(default=dict, blank=True)
    version = models.PositiveIntegerField(default=0)
    confirmed = models.BooleanField(default=False)


class Posting(models.Model):
    class Disposition(models.TextChoices):
        ACTIVE = '', 'Active'
        ARCHIVED = 'archived', 'Archived'
        REMOVED = 'removed', 'Removed'

    provider_id = models.CharField(max_length=1000, unique=True)
    company = models.CharField(max_length=200)
    role = models.CharField(max_length=200)
    url = models.URLField(max_length=2000, blank=True)
    canonical_url = models.CharField(max_length=2000, blank=True, db_index=True)
    location = models.CharField(max_length=200, blank=True)
    description = models.TextField(blank=True)
    publisher = models.CharField(max_length=200, blank=True)
    source_links = models.JSONField(default=list, blank=True)
    work_style = models.CharField(max_length=20, blank=True)
    employment_type = models.CharField(max_length=100, blank=True)
    posted_at = models.DateTimeField(null=True, blank=True)
    retrieved_at = models.DateTimeField(auto_now=True)
    content_hash = models.CharField(max_length=64)
    # Hidden postings are kept, so later searches recognise them instead of adding them again.
    disposition = models.CharField(max_length=20, choices=Disposition.choices,
                                   default=Disposition.ACTIVE, blank=True, db_index=True)
    application = models.ForeignKey('applications.Application', null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name='discovered_postings')

    class Meta:
        ordering = ['-retrieved_at', '-pk']


class Assessment(models.Model):
    posting = models.ForeignKey(Posting, on_delete=models.CASCADE, related_name='assessments')
    cache_key = models.CharField(max_length=64, unique=True)
    profile_version = models.PositiveIntegerField()
    content_hash = models.CharField(max_length=64)
    model = models.CharField(max_length=200)
    scoring = models.JSONField(default=dict)
    rubric = models.CharField(max_length=30)
    skills_points = models.PositiveSmallIntegerField()
    experience_points = models.PositiveSmallIntegerField()
    score = models.PositiveSmallIntegerField(db_index=True)
    explanation = models.TextField()
    matched = models.JSONField(default=list)
    gaps = models.JSONField(default=list)
    unknowns = models.JSONField(default=list)
    evidence = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)


class Run(models.Model):
    class State(models.TextChoices):
        QUEUED = 'queued', 'Queued'
        RUNNING = 'running', 'Running'
        COMPLETE = 'complete', 'Complete'
        FAILED = 'failed', 'Failed'
        CANCELLED = 'cancelled', 'Cancelled'

    kind = models.CharField(max_length=20, default='search')
    scoring = models.JSONField(default=dict)
    parameters = models.JSONField(default=dict)
    profile_version = models.PositiveIntegerField()
    # Immutable snapshot: a profile edit cannot change an in-flight assessment.
    profile_facts = models.JSONField(default=dict)
    model = models.CharField(max_length=200)
    state = models.CharField(max_length=20, choices=State.choices, default=State.QUEUED)
    postings = models.ManyToManyField(Posting, blank=True, related_name='runs')
    processed = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)
    failed_count = models.PositiveIntegerField(default=0)
    message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    heartbeat_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-pk']


class ScoringSettings(models.Model):
    prompt = models.TextField(max_length=12000)
    skills_weight = models.PositiveSmallIntegerField(default=70)

    @property
    def experience_weight(self):
        return 100 - self.skills_weight


class PostingSource(models.Model):
    posting = models.ForeignKey(Posting, on_delete=models.CASCADE, related_name='sources')
    publisher = models.CharField(max_length=200, db_index=True)
    last_seen = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=['posting', 'publisher'], name='unique_posting_source')]


class AIUsage(models.Model):
    """One row per OpenAI request, written before the call so crashes still count."""
    class Purpose(models.TextChoices):
        EXTRACT = 'extract', 'Résumé extraction'
        SCORE = 'score', 'Job scoring'

    class Outcome(models.TextChoices):
        STARTED = 'started', 'Started'
        SUCCESS = 'success', 'Success'
        FAILED = 'failed', 'Failed'

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    model = models.CharField(max_length=200)
    outcome = models.CharField(max_length=20, choices=Outcome.choices, default=Outcome.STARTED)
    # Unknown when a request fails before OpenAI reports usage.
    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
