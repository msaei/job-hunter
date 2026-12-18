import logging
import time
from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections
from discovery.services import work_once
from discovery.utils import describe_error

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Process queued discovery searches and scoring. Run one worker beside the local web server.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='Process one queued run, then exit.')

    def handle(self, *args, **options):
        self.stdout.write('Discovery worker ready. Press Ctrl-C to stop.')
        try:
            while True:
                close_old_connections()
                try:
                    worked = work_once()
                except Exception as exc:
                    logger.error('Worker error: %s', describe_error(exc))
                    if options['once']:
                        raise CommandError('The queued run could not be processed.') from None
                    time.sleep(5)
                    continue
                if options['once']:
                    return
                if not worked:
                    time.sleep(2)
        except KeyboardInterrupt:
            self.stdout.write('Worker stopped. Interrupted runs become retryable after five minutes.')
