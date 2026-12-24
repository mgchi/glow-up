"""The settings that `glow-up config` shows and changes."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from context_store import Problem, Settings
from operating_config import OPTIONS, change, show
from test_support import Sandbox


class ConfigTests(Sandbox):
    def raw(self) -> dict:
        return json.loads(self.settings_path.read_text())

    def test_a_setting_is_shown_set_and_reset(self) -> None:
        self.assertIn('ask.timeout = 480\n', self.glow_up('config', 'show'))
        self.assertEqual(self.glow_up('config', 'set', 'ask.timeout', '600'), 'ask.timeout = 600 (default 480)\n')
        self.assertEqual(self.raw()['ask'], {'timeout': 600})
        self.assertIn('ask.timeout = 600 (default 480)', self.glow_up('config', 'show', 'ask'))
        self.assertEqual(self.glow_up('config', 'show', 'ask.timeout'), 'ask.timeout = 600 (default 480)\nSeconds to wait for a second opinion. It takes 1 to 3600.\n')
        self.assertEqual(self.glow_up('config', 'reset', 'ask.timeout'), 'ask.timeout = 480\n')
        self.assertEqual(self.raw()['ask'], {})
        self.assertEqual(self.glow_up('config', 'reset', 'ask.timeout'), 'ask.timeout = 480\n')

    def test_everyday_settings_come_first(self) -> None:
        # The ones of the source refresh are listed where it is on, or on request.
        said = self.glow_up('config', 'show')
        self.assertLess(len(said.splitlines()), 10)
        self.assertIn('glow-up config show refresh', said)
        self.assertIn('refresh.sources.slack.mcp_server = "slack"', self.glow_up('config', 'show', 'refresh'))
        self.configure(refresh={'enabled': True, 'project': 'my-app'})
        self.assertIn('refresh.enabled = true (default false)', self.glow_up('config', 'show'))

    def test_what_a_setting_cannot_hold_changes_nothing(self) -> None:
        before = self.settings_path.read_bytes()
        for key, value, reason in (('ask.timeout', '0', '1 to 3600'), ('ask.timeout', 'true', '1 to 3600'), ('ask.timeout', 'soon', '1 to 3600'), ('ask.claude.effort', 'extreme', 'low, medium, high, xhigh, max'), ('ask.codex.model', 'a b', 'text'),
                                   ('capture_days', '31', '1 to 30'), ('capture_days', '1.5', '1 to 30'), ('refresh.max_window_days', '0', '1 to 90'), ('refresh.enabled', '1', 'true or false'), ('refresh.project', 'missing', 'no registered project'),
                                   ('refresh.sources.fake.enabled', 'true', 'Name one setting'), ('projects', '[]', 'Name one setting'), ('context_root', '/x', 'Name one setting')):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(Problem, reason):
                change(self.settings_path, key, value, reset=False)
        self.assertIn('ask.timeout takes 1 to 3600', self.glow_up('config', 'set', 'ask.timeout', status=1))
        self.assertIn('There is no setting asks', self.glow_up('config', 'show', 'asks', status=1))
        self.assertEqual(self.settings_path.read_bytes(), before)

    def test_changes_made_at_once_are_all_kept_and_so_is_the_rest(self) -> None:
        self.configure(future_option=['keep'], providers=[{'name': 'codex', 'model': 'old'}])
        values = {'ask.timeout': '60', 'ask.codex.model': 'one', 'ask.claude.model': 'two', 'capture_days': '3', 'refresh.incremental_budget_usd': '1.5', 'refresh.sources.notion.enabled': 'false'}
        with ThreadPoolExecutor(6) as pool:
            list(pool.map(lambda item: change(self.settings_path, *item, reset=False), values.items()))
        for key, value in values.items():
            self.assertTrue(show(self.settings_path, key)[0].startswith(f'{key} = {json.dumps(json.loads(value) if value[0].isdigit() or value == "false" else value)}'), key)
        self.assertEqual((self.raw()['future_option'], self.raw()['providers']), (['keep'], [{'name': 'codex', 'model': 'old'}]))
        self.assertEqual(Settings(self.settings_path).capture_days, 3)

    def test_the_source_refresh_gets_its_files_when_it_is_turned_on(self) -> None:
        with patch('operating_config.installed_home', return_value=self.home):
            self.glow_up('config', 'set', 'refresh.project', 'my-app')
            said = self.glow_up('config', 'set', 'refresh.enabled', 'true')
        folder = self.home / '.context-refresh'
        self.assertIn(f'then run {folder}/refresh.sh', said)
        self.assertEqual(sorted(str(path.relative_to(folder)) for path in folder.rglob('*') if path.is_file()),
                         ['agents/common.md', 'agents/granola.md', 'agents/linear.md', 'agents/notion.md', 'agents/slack.md', 'prompt.md', 'refresh.sh'])
        self.assertTrue((folder / 'refresh.sh').stat().st_mode & 0o100)
        # The person's own words in them stay.
        self.write(folder / 'prompt.md', 'Mine.')
        with patch('operating_config.installed_home', return_value=self.home):
            self.glow_up('config', 'set', 'refresh.enabled', 'true')
        self.assertEqual((folder / 'prompt.md').read_text(), 'Mine.')

    def test_every_setting_says_what_it_does_and_holds_its_default(self) -> None:
        for key, (default, _, about) in OPTIONS.items():
            with self.subTest(key=key):
                self.assertTrue(about.endswith('.'))
                self.assertEqual(show(self.settings_path, key)[0], f'{key} = {json.dumps(default)}')


if __name__ == '__main__':
    unittest.main()
