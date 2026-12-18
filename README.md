# Job Hunter

A personal job application workspace built with Python, Django templates, and SQLite.

## Local setup

Requires Python 3.10–3.14 and internet access to install dependencies.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py check
python manage.py runserver
```

Open http://127.0.0.1:8000. To use the optional Django admin, run `python manage.py createsuperuser` and visit `/admin/`.

Supports creating, editing, searching, and filtering applications, saving job descriptions, recording application and follow-up dates, attaching application documents, and discovering jobs with AI fit assessments. AI résumé tailoring, inbox integration, and contact research are planned.

## Discover jobs and match your skills

Open **Discover jobs**, enter a role or keywords and choose **Find jobs**. Location is optional. Search uses only JSearch and requires no profile or OpenAI key. To request a score, confirm **My profile** and choose **Score with AI** on a result or its detail page. Discovered postings stay separate from your application list until you save them. Saving creates an application with status **Saved**; repeated saves open the existing application and preserve its status and notes.

### API setup

For AI features, create an OpenAI API key with API credits/billing. For job searches, get a JSearch key from [OpenWeb Ninja](https://www.openwebninja.com/api/jsearch). ChatGPT Plus does **not** include API usage. JSearch searches Google for Jobs-indexed postings, including LinkedIn, Indeed, and other publishers; it does not provide complete coverage or live confirmation that a job is open.

Copy `.env.example` to `.env` and fill in your keys. The server and worker load this file automatically at startup:

```sh
source .venv/bin/activate
python manage.py migrate
python manage.py runserver
```

In a second terminal in this repository, activate the virtual environment, then run:

```sh
python manage.py discovery_worker
```

The application loads `.env` from the repository root, regardless of the current working directory. Exported API keys take precedence. For OPENAI_MODEL, a nonempty value in .env takes precedence over an older shell value. Restart both server and worker after changing keys. `OPENAI_MODEL` defaults to `gpt-5.4-mini` and can be changed to a Responses API model supporting structured outputs. Keep keys out of source control. Install the updated requirements before starting. For a single queued run, use `python manage.py discovery_worker --once`.

### Profile and scoring

Upload a PDF, DOCX, UTF-8 HTML/TXT résumé (up to 20 MB), or paste its text. Résumé extraction sends text to OpenAI and produces an editable draft; you must review and confirm the facts before job matching. Uploaded résumé files are not stored. Scanned PDFs need pasted text; OCR is not included. You can also enter your profile manually without extraction.

Only confirmed skills and experience are sent for job scoring. Avoid including contact details or sensitive personal information in those fields. Structured responses use `store=False`; this does not override the provider's separate API retention policies. Profile facts and assessment history are stored locally in SQLite.

### Searching, filtering and scoring

Each search requests up to three pages (30 listings) from JSearch. Remote and employment type use provider filters. Hybrid and on-site add words to the provider query. A posting's work arrangement is unknown when the provider gives no explicit arrangement or positive remote flag. Search results may be incomplete.

Search results default to your latest search. Open a previous search or switch to **All collected jobs**. Filters apply locally and make no external requests. All keywords must occur in the title or description. Use double quotes for a phrase. Date ranges include both endpoints in the app's local time zone. **Settings → Job data sources** counts each job once per observed publisher, including alternate links. A job can appear under several publishers.

Each **Score with AI** click queues only the selected job. You can queue several different jobs. Duplicate clicks reuse pending or current scores. New scores combine two independent ratings out of 100 using the weights in **Settings** (default 70% skills, 30% experience). Preview the full system prompt without making a model request. Changes to the scoring instructions or weights affect future requests, including retries. Jobs already queued use the settings and confirmed profile from the time of the click.

Scores are estimates. View details for evidence, gaps, and previous assessments. A different profile version, job title or description, model, or scoring configuration makes a score stale. Request a new score individually. Restoring matching settings reuses the corresponding assessment. Existing 70/30 assessments are retained under the defaults.

### AI usage limit

Settings shows today's AI calls and tokens. `AI_DAILY_CALL_LIMIT` in `.env` (default 50) caps résumé extraction and scoring together; failed calls count, and the count resets at local midnight. Use 0 to block AI calls. Restart the server and worker after changing it. A call that the OpenAI client retries automatically counts once, so also set a spending limit in your OpenAI account.

### Archiving and removing jobs

Choose **×** on a result to remove a job that is not relevant, or tick several jobs to remove, archive or save them together. **Archived** and **Removed** have their own tabs, where jobs can be restored. Nothing is deleted: scores and saved applications are kept, and later searches leave these jobs hidden. The same job reposted with a different ID and link counts as a new job. Removing a job cancels its score request if it is still queued.

### Recovery and verification

Restart the server and worker after upgrading and applying migrations. One worker processes the queue in order. Searches are limited to one active search at a time. Interrupted runs become retryable after five minutes. A search that is still queued can be cancelled. Unexpected errors are logged to the terminal by type and code location, without personal data. Retry a failed score from its job, or retry a failed search to fetch pages again using JSearch credits. Partial results remain available. Jobs without a description cannot be scored.

To verify, find jobs and check that new jobs are unscored. Filter by company, score one result, then open its details and return to the same filters. Save twice and verify only one application exists. Automated tests mock both APIs.

## Attachments

Open an application and use **Add an attachment**. Choose a category (résumé, cover letter, application screenshot, confirmation email, or other) and a file. Each upload is kept separately, even when filenames match, so submitted versions are preserved.

Supported formats: PDF, HTML/HTM, DOCX, PNG, JPG/JPEG, WEBP, EML, MSG, and TXT; maximum 20 MB per file. Save confirmation emails as EML/MSG, PDF, or text before uploading. Files are downloaded rather than rendered in the browser, including HTML.

Files live in the ignored `media/` directory; metadata lives in SQLite. Back up **both** `media/` and `db.sqlite3` to preserve attachments. Removal requires checking a confirmation box and permanently deletes the attachment and its file. Downloads use application routes rather than a public media directory; the local app still has no login.

This is a local, single-user development app. Application pages do not require login. Bind the development server to localhost; authentication and production settings are required before hosting it.

## Status history

Each application page lists its status changes with dates, including changes made by CSV import. Recording starts with this version; earlier changes are not reconstructed.

## CSV import and export

The applications page provides **Export all applications (CSV)** and **Import CSV**. Export includes every application, regardless of filters, with IDs, application fields, and timestamps. CSV does not contain attachments; keep backing up `media/` separately. Excel and ZIP exports are planned.

Use an export as the import template. CSV files must be UTF-8, comma-separated, at most 5 MB and 1,000 application rows. `company` and `role` are required headers; dates use `YYYY-MM-DD`. Status accepts saved, preparing, applied, interviewing, offer, rejected, withdrawn, or their display labels. Unknown or duplicate headers and invalid rows are rejected before any changes are saved.

Upload to preview actions, then confirm to save. IDs refer to this database: known IDs are skipped by default, or updated when **Update existing applications using CSV IDs** is selected. Missing columns preserve existing values; blank cells clear them. Timestamps are exported for reference and ignored on import. To import into another database, clear the ID column first.

Rows without IDs create applications unless company and role, or a nonempty job URL, match an existing record; those matches are skipped. If two distinct openings share company and role, add them manually. Duplicate rows within a CSV must be resolved before importing. Imports never delete records or alter attachments.

Potential spreadsheet formulas and leading apostrophes are escaped with an apostrophe on export, then unescaped on re-import. Importing external CSVs uses the same convention. Exported descriptions and notes preserve commas, Unicode, quotes, and line breaks.

## Validation

```sh
pip install -r requirements-dev.txt
ruff check .
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
```

GitHub Actions runs the same commands on pull requests and on pushes to `main`. `requirements.txt` pins exact versions; update them deliberately and rerun the tests.

Attachment tests use temporary file storage and cover upload validation, version preservation, downloads, application association, and confirmed removal.

See [architecture decisions](docs/architecture.md) for the intended direction.
