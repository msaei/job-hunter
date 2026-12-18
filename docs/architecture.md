# Initial architecture decisions

## Agreed direction

Python and Django, starting with a personal tool. The owner reviews technology decisions; public-product architecture will be revisited later.

## Initial implementation choices

- Django 5.2 LTS: an established supported release compatible with the installed Python 3.14.
- Django templates and ordinary forms: keep the initial interface in one Python application.
- SQLite: local development without a database service. Revisit PostgreSQL when deployment or concurrency requires it.
- Django ORM and migrations: use Django's native data layer.

These implementation choices are reversible. Discovery uses JSearch for indexed job data and OpenAI's Responses API for reviewed résumé extraction and structured fit assessments. Both integrations sit behind small service interfaces. No frontend framework, cloud host, or agent framework has been selected.

## Job discovery

Discovered postings are stored separately from applications. A confirmed, versioned personal profile provides skills and experience; location and work preferences are separate search/filter inputs. Saving a posting creates a Saved application, or reuses an existing application with the same normalized URL without overwriting its status or notes.

Search tasks fetch at most 30 postings without scoring. Independent scoring tasks target one explicitly selected posting each. The SQLite queue serializes duplicate checks and stores a snapshot of scoring instructions, weights, model and profile for each scoring task. Publisher observations include primary and alternative sources, with one last-seen timestamp per job and publisher. Start one `discovery_worker` management command alongside the web server. Network requests occur outside transactions. Running jobs have bounded request retries and a heartbeat; interrupted jobs become retryable after five minutes. Existing results survive provider and scoring failures.

Assessments record profile/content/model/rubric versions and reuse cached results. AI output is schema-validated, rendered as text, and has no action tools. Uploaded résumé files are processed in memory; confirmed profile facts, extraction drafts, search snapshots, and assessments are stored in SQLite. API keys come from environment variables. See the README for setup and recovery.

Scores become stale only when scored content (job title or description), the profile, the model or the scoring settings change. Every OpenAI request reserves an `AIUsage` row before it is sent, so the web server and worker share one daily limit. Logs contain exception types and code locations, never messages, prompts or profile facts.

## Application history

`Application.save()` records status transitions in `StatusChange` within the same transaction. `QuerySet.update()` and `bulk_create()` bypass it, so avoid them for status changes.

## Next increments

1. Verify the core tracker locally and refine its fields against real applications.
2. Attachments implemented locally: submitted résumé, cover letter, confirmation email, and screenshot; add authentication before deployment.
3. Refine the implemented résumé draft/profile review workflow against the master résumé; add richer structured facts and a retained visual reference when needed.
4. Add a hosted-model tailoring experiment with structured proposals, supporting source facts, manual review, and HTML-to-PDF export.
5. Tokens, latency and prompt/model versions are recorded; add cost and user edits. Evaluate factual accuracy and relevance using representative job descriptions.
6. Add sourced contact research and outreach drafts; expand the implemented job discovery and matching with additional providers as needed.

Treat job descriptions and retrieved pages as untrusted input. Any later AI tools must use explicit permissions and must not send messages or submit applications without the owner's review.

Avoid adding orchestration services until a concrete workflow needs them. Keep model calls behind a small interface so a local model can later be evaluated against the same examples.
