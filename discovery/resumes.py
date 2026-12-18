from html.parser import HTMLParser
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
from .ai import ServiceError


class PlainHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {'script', 'style'}:
            self.hidden += 1
        if tag in {'p', 'div', 'br', 'li', 'h1', 'h2', 'h3', 'tr'}:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in {'script', 'style'} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def html_text(value):
    parser = PlainHTML()
    parser.feed(value)
    # Flush buffered text; input ending in an ampersand term such as 'AT&T' is held back otherwise.
    parser.close()
    return ''.join(parser.parts).strip()


def resume_text(upload):
    suffix = Path(upload.name).suffix.lower()
    content = upload.read(20 * 1024 * 1024 + 1)
    if len(content) > 20 * 1024 * 1024:
        raise ServiceError('Maximum résumé size is 20 MB.')
    try:
        if suffix == '.pdf':
            from pypdf import PdfReader
            reader = PdfReader(BytesIO(content))
            if reader.is_encrypted:
                raise ServiceError('Use an unencrypted PDF or paste résumé text.')
            if len(reader.pages) > 30:
                raise ServiceError('Use a résumé of at most 30 pages or paste text.')
            text = '\n'.join(page.extract_text() or '' for page in reader.pages)
        elif suffix == '.docx':
            from docx import Document
            with ZipFile(BytesIO(content)) as archive:
                if sum(item.file_size for item in archive.infolist()) > 40 * 1024 * 1024:
                    raise ServiceError('This DOCX is too large when expanded. Paste résumé text instead.')
            document = Document(BytesIO(content))
            text = '\n'.join([p.text for p in document.paragraphs] +
                             [cell.text for table in document.tables for row in table.rows for cell in row.cells])
        elif suffix in {'.txt', '.html', '.htm'}:
            text = content.decode('utf-8-sig')
            if suffix != '.txt':
                text = html_text(text)
        else:
            raise ServiceError('Choose PDF, DOCX, HTML, or TXT.')
    except ServiceError:
        raise
    except Exception as exc:
        raise ServiceError('Could not read this résumé. Use a valid file or paste its text.') from exc
    text = text.strip()
    if not text:
        raise ServiceError('No text was found. For scanned PDFs, paste the résumé text instead.')
    if len(text) > 60000:
        raise ServiceError('Limit résumé text to 60,000 characters.')
    return text
