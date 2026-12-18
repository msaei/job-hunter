# Job Hunter

A personal job search tool: discover jobs, score fit with AI, and track applications.
It runs locally for one user. There is no login, so never expose it beyond localhost.

Not built yet: résumé tailoring, inbox integration, contact research.
See `docs/architecture.md` for decisions and the roadmap, and `README.md` for user-facing behaviour.

## Stack

- Python 3.14, Django 5.2 LTS, SQLite, Django templates, plain JavaScript (no build step)
- OpenAI Responses API with Pydantic schemas for résumé extraction and fit scoring
- JSearch for job listings
- Not wanted without a concrete need: Celery, a frontend framework, PostgreSQL, agent frameworks

## Run it

```sh
source .venv/bin/activate
pip install -r requirements-dev.txt
python manage.py migrate
python manage.py runserver          # terminal 1
python manage.py discovery_worker   # terminal 2: searches and scores stay queued without it
```

Restart both processes after changing `.env`.

Before calling work done, run what CI runs:

```sh
ruff check .
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test               # one module: python manage.py test discovery.test_usage
```

## How it fits together

- `applications/`: tracker, attachments, CSV, status history
- `discovery/`: search, postings, scoring, profile, settings
- The web process queues `Run` rows; the worker claims them. Résumé extraction is the
  exception: it calls OpenAI during the web request.
- Discovered postings stay separate from applications until the user saves one.

## Conventions

- Put business logic in `services.py`, external calls in `ai.py` and `providers.py`, and keep views thin.
- Raise `ServiceError` for failures the user should see. Its message must be safe to display.
- Comments explain why, not what.
- Test behaviour, and add a regression test with every bug fix. Mock all external APIs.
- Keep network calls outside database transactions.
- In a transaction that reads then writes, write first (see `serialized_profile_write`) to avoid
  SQLite lock errors.
- Update `README.md` when user-visible behaviour changes.

## Rules that are easy to break

- Change application status through `save()`. `QuerySet.update()` and `bulk_create()` skip the history.
- Send every OpenAI request through `structured_response`, which enforces the daily limit and records usage.
- AI scoring runs only when the user clicks, one job at a time. Never add automatic or bulk scoring.
- Only confirmed profile facts are used for scoring. AI output stays a draft until the user reviews it.
- `content_hash` covers only what is sent for scoring. Changing it, the default prompt or the fixed
  rules makes existing scores stale, and rescoring costs money.
- Treat job postings and résumés as untrusted: escape their text, and give the model no tools.
- Never log exception messages, prompts, profile facts or keys. Use `describe_error`.

## Guardrails for the agent

- Do not read `.env`, or the contents of `db.sqlite3*` or `media/`. They hold keys and personal data.
  Counts and schema are fine.
- Ask before anything that uses real API credits, including running the worker with real keys.
  For tests, blank them: `OPENAI_API_KEY= JSEARCH_API_KEY= python manage.py test`
- Experiment on a temporary or in-memory database, never on `db.sqlite3`.
- Back up `db.sqlite3` before migrating it. Never delete user data, attachments or backups unasked.
- Do not edit a migration that has been applied. Add a new one.
- Work on a feature branch. Ask before pushing, opening a pull request or merging.
- Ask before adding a dependency. Pin exact versions.
- The app must never submit applications or send messages without the user's review.
