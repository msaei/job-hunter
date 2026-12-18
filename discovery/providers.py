import json
import socket
import time
from datetime import datetime, timezone as dt_timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from django.conf import settings
from django.utils.dateparse import parse_datetime
from .ai import ServiceError
from .resumes import html_text
from .utils import safe_url, canonical_url, content_hash


class JSearchProvider:
    """Bounded provider adapter. Yields pages so partial results survive later failures."""
    def pages(self, parameters):
        if not settings.JSEARCH_API_KEY:
            raise ServiceError('Set JSEARCH_API_KEY to fetch jobs.')
        style = parameters.get('work_style')
        query = parameters['query']
        if style in ('hybrid', 'onsite'):
            query += ' hybrid' if style == 'hybrid' else ' on-site'
        if parameters.get('location'):
            query += ' in ' + parameters['location']
        params = {
            'query': query,
            'country': parameters['country'], 'date_posted': parameters['date_posted'],
            'work_from_home': str(style == 'remote' or parameters.get('remote', False)).lower(), 'num_pages': 1,
        }
        if parameters.get('employment_type'):
            params['employment_types'] = parameters['employment_type']
        cursors = set()
        for _ in range(3):
            request = Request('https://api.openwebninja.com/jsearch/search-v2?' + urlencode(params),
                              headers={'x-api-key': settings.JSEARCH_API_KEY})
            payload = self._request(request)
            data = payload.get('data')
            if payload.get('status') != 'OK' or not isinstance(data, dict) or not isinstance(data.get('jobs'), list):
                raise ServiceError('JSearch returned an unexpected response. Try again later.')
            yield data['jobs'][:10]
            cursor = data.get('cursor')
            if not data['jobs'] or not cursor:
                break
            if not isinstance(cursor, str):
                raise ServiceError('JSearch returned an invalid pagination cursor.')
            if cursor in cursors:
                break
            cursors.add(cursor)
            params['cursor'] = cursor

    def _request(self, request):
        for attempt in range(2):
            try:
                with urlopen(request, timeout=25) as response:
                    content = response.read(5 * 1024 * 1024 + 1)
                if len(content) > 5 * 1024 * 1024:
                    raise ServiceError('JSearch response exceeded the size limit.')
                payload = json.loads(content)
                if not isinstance(payload, dict):
                    raise ServiceError('JSearch returned an invalid response.')
                return payload
            except HTTPError as exc:
                if attempt == 0 and exc.code >= 500:
                    time.sleep(1)
                    continue
                raise ServiceError('JSearch request failed. Check API credentials, quota, and provider availability.') from exc
            except (URLError, TimeoutError, socket.timeout) as exc:
                if attempt == 0:
                    time.sleep(1)
                    continue
                raise ServiceError('Could not reach JSearch. Check your connection and retry.') from exc
            except (ValueError, UnicodeError) as exc:
                raise ServiceError('JSearch returned an unreadable response.') from exc


def normalize(raw):
    if not isinstance(raw, dict):
        return None
    def string(key, length):
        value = raw.get(key)
        return value.strip()[:length] if isinstance(value, str) else ''
    provider_id, company, role = string('job_id', 1000), string('employer_name', 200), string('job_title', 200)
    if not provider_id or not company or not role:
        return None
    description = html_text(string('job_description', 100000))
    location = string('job_location', 200) or ', '.join(filter(None, [
        string('job_city', 100), string('job_state', 100), string('job_country', 100)]))[:200]
    posted_at = None
    try:
        date = raw.get('job_posted_at_datetime_utc')
        if isinstance(date, str):
            posted_at = parse_datetime(date)
        elif isinstance(raw.get('job_posted_at_timestamp'), (float, int)):
            posted_at = datetime.fromtimestamp(raw['job_posted_at_timestamp'], tz=dt_timezone.utc)
        if posted_at and posted_at.tzinfo is None:
            posted_at = posted_at.replace(tzinfo=dt_timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        posted_at = None
    url = safe_url(raw.get('job_apply_link'))
    links = []
    options = raw.get('apply_options')
    for option in (options if isinstance(options, list) else [])[:30]:
        if isinstance(option, dict) and safe_url(option.get('apply_link')):
            links.append({'publisher': str(option.get('publisher') or 'Source')[:200],
                          'url': safe_url(option['apply_link'])})
    if not url and links:
        url = links[0]['url']
    # False remote flags do not establish on-site work (hybrid may also be false).
    work_style = string('work_arrangement', 20).lower().replace('-', '').replace(' ', '')
    if work_style not in ('hybrid', 'onsite', 'remote'):
        work_style = 'remote' if raw.get('job_is_remote') is True else ''
    types = raw.get('job_employment_types')
    employment = string('job_employment_type', 100)
    if not employment and isinstance(types, list):
        employment = ', '.join(value for value in types if isinstance(value, str))[:100]
    fields = dict(company=company, role=role, location=location, description=description,
                  work_style=work_style, employment_type=employment)
    return dict(fields, provider_id=provider_id, url=url, canonical_url=canonical_url(url),
                publisher=string('job_publisher', 200), source_links=links, posted_at=posted_at,
                content_hash=content_hash(role, description))
