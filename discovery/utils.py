import hashlib
import json
import traceback
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from django.core.validators import URLValidator
from django.core.exceptions import ValidationError


def safe_url(value):
    if not isinstance(value, str) or len(value) > 2000:
        return ''
    try:
        URLValidator(schemes=['https', 'http'])(value)
        parts = urlsplit(value)
        if parts.username or parts.password:
            return ''
    except (ValidationError, ValueError):
        return ''
    return value


def canonical_url(value):
    value = safe_url(value)
    if not value:
        return ''
    parts = urlsplit(value)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith('utm_') and k.lower() not in {'trk', 'trackingid', 'ref', 'source'}]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip('/'),
                       urlencode(sorted(query)), ''))


def content_hash(role, description):
    """Identify the posting content sent for scoring; other fields never make a score stale."""
    return digest({'role': role, 'description': description})


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def describe_error(error):
    """Exception type and code locations only: messages may contain keys or personal data."""
    frames = traceback.extract_tb(error.__traceback__)[-4:]
    return type(error).__name__ + ' at ' + ' > '.join(f'{Path(f.filename).name}:{f.lineno}' for f in frames)
