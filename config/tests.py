import os
from pathlib import Path
import runpy
import tempfile
from unittest.mock import patch

from django.test import SimpleTestCase


class EnvironmentSettingsTests(SimpleTestCase):
    def load_settings(self, env_text=None, environment=None):
        # Load the actual settings beside a synthetic .env, never the user's keys.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / 'config'
            config.mkdir()
            settings_file = config / 'settings.py'
            settings_file.write_text(Path(__file__).with_name('settings.py').read_text())
            if env_text is not None:
                (root / '.env').write_text(env_text)
            with patch.dict(os.environ, environment or {}, clear=True):
                return runpy.run_path(str(settings_file))

    def test_server_and_worker_settings_find_root_env_without_shell_exports(self):
        loaded = self.load_settings(
            'OPENAI_API_KEY="fake-openai"\nJSEARCH_API_KEY=fake-jsearch\nOPENAI_MODEL=fake-model\n')
        self.assertEqual(loaded['OPENAI_API_KEY'], 'fake-openai')
        self.assertEqual(loaded['JSEARCH_API_KEY'], 'fake-jsearch')
        self.assertEqual(loaded['OPENAI_MODEL'], 'fake-model')

    def test_explicit_environment_takes_precedence_over_file(self):
        loaded = self.load_settings('OPENAI_API_KEY=file-key\n', {'OPENAI_API_KEY': 'environment-key'})
        self.assertEqual(loaded['OPENAI_API_KEY'], 'environment-key')

    def test_missing_env_file_still_allows_tracker_startup(self):
        loaded = self.load_settings()
        self.assertEqual(loaded['OPENAI_API_KEY'], '')
        self.assertEqual(loaded['JSEARCH_API_KEY'], '')
        self.assertEqual(loaded['OPENAI_MODEL'], 'gpt-5.4-mini')

    def test_local_model_replaces_stale_reloader_value(self):
        loaded = self.load_settings('OPENAI_MODEL=gpt-5.4-mini\n', {'OPENAI_MODEL': 'gpt-5-mini'})
        self.assertEqual(loaded['OPENAI_MODEL'], 'gpt-5.4-mini')

    def test_daily_ai_limit_default_blank_and_zero(self):
        for text, expected in [(None, 50), ('AI_DAILY_CALL_LIMIT=\n', 50), ('AI_DAILY_CALL_LIMIT=0\n', 0)]:
            with self.subTest(text=text):
                self.assertEqual(self.load_settings(text)['AI_DAILY_CALL_LIMIT'], expected)
