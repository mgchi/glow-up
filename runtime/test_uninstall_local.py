"""Removing Glow Up: what it wrote goes, and everything of the user's stays."""

import json
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch

from context_store import Problem
from install_local import install
from test_install_local import OTHER, InstallTests, tree
from uninstall_local import uninstall

KEPT = ('.config/agent-context/', 'context/', '.context-refresh/', 'code/')


class UninstallTests(InstallTests):
    def setUp(self) -> None:
        super().setUp()
        self.written = {
            self.claude: json.dumps({'model': 'native', 'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': [OTHER]}], 'Stop': [{'hooks': [OTHER]}]}}),
            self.codex_hooks: json.dumps({'hooks': {'Stop': [{'hooks': [OTHER]}]}}),
            self.codex: '# Retain this comment.\nmodel = "native"\n',
            self.home / '.claude/CLAUDE.md': 'My rules.\n',
        }
        for path, text in self.written.items():
            self.write(path, text)
        self.configure(refresh={'enabled': True, 'project': 'my-app'})
        self.store.save('my-app', 'deploy', 'Deploy with make ship.', 'x', 'prompt-1')
        self.before = tree(self.home)
        install(self.home)
        self.glow_up('project', 'add', '--advisers', 'off')
        # `./install` puts the Python environment in the runtime folder.
        self.write(self.runtime / '.venv/bin/python', '#!/bin/sh\n')
        self.commands = [self.home / '.local/bin' / name for name in ('glow-up', 'agent-context')]

    def assert_removed(self) -> None:
        for path in (self.claude, self.codex_hooks):
            self.assertEqual(json.loads(path.read_text()), json.loads(self.written[path]))
        self.assertEqual((self.home / '.claude/CLAUDE.md').read_text(), 'My rules.\n')
        self.assertIn('# Retain this comment.', self.codex.read_text())
        # A file that a later release installs has to be removed here, or kept on purpose.
        self.assertEqual([name for name in tree(self.home) if name not in self.before and not name.startswith(KEPT)], [])
        self.assertFalse((self.home / '.context-refresh/refresh.sh').exists())
        for name in ('.config/agent-context/settings.json', 'context/local/state.sqlite3', '.context-refresh/prompt.md'):
            self.assertTrue((self.home / name).is_file(), name)
        self.assertEqual(self.saved(), [('my-app', 'deploy', 'Deploy with make ship.')])

    def test_it_first_says_what_it_would_do(self) -> None:
        before = tree(self.home)
        said = self.glow_up('uninstall')
        self.assertEqual(tree(self.home), before)
        for path in (self.runtime, *self.commands, self.claude, self.codex_hooks, self.home / '.config/agent-context', self.context):
            self.assertIn(f'  {path}\n', said)
        self.assertIn('glow-up uninstall --apply', said)

    def test_it_removes_what_it_installed_and_keeps_the_rest(self) -> None:
        said = self.glow_up('uninstall', '--apply')
        self.assert_removed()
        self.assertIn('Delete them yourself if you no longer want them.', said)
        backup = Path(said.split('with backups in ')[1].split(':')[0])
        self.assertEqual(len(list(backup.iterdir())), 2)
        self.assertEqual(self.glow_up('uninstall', '--apply'), 'Glow Up is not installed here. Nothing to remove.\n')

    def test_it_can_be_installed_again(self) -> None:
        uninstall(self.home, apply=True)
        self.assertIn('is installed. Restart', install(self.home))
        self.assertIn('Deploy with make ship.', self.starts_with())

    def test_a_home_whose_name_needs_quoting(self) -> None:
        home = self.home / "o'brien home"
        install(home)
        uninstall(home, apply=True)
        self.assertEqual([json.loads((home / name).read_text()) for name in ('.claude/settings.json', '.codex/hooks.json')], [{}, {}])
        self.assertEqual(list((home / '.local/bin').iterdir()), [])

    def test_a_run_that_dies_while_deleting_is_finished_by_the_next(self) -> None:
        with patch.object(shutil, 'rmtree', side_effect=OSError('disk error')), self.assertRaises(OSError):
            uninstall(self.home, apply=True)
        # What is half deleted never stays where a new installation goes.
        self.assertFalse(self.runtime.exists())
        uninstall(self.home, apply=True)
        self.assert_removed()

    def test_a_failed_edit_puts_every_file_back_and_keeps_the_command(self) -> None:
        before = tree(self.home)
        write = uninstall.__globals__['atomic_text']
        calls: list[Path] = []

        def failing(path: Path, text: str, mode: int = 0o600) -> None:
            calls.append(path)
            if len(calls) == 2:
                raise OSError('disk error')
            write(path, text, mode)

        with patch('uninstall_local.atomic_text', side_effect=failing), self.assertRaises(OSError):
            uninstall(self.home, apply=True)
        after = tree(self.home)
        self.assertEqual([name for name in before if after.get(name) != before[name]], [])
        self.assertEqual([name for name in after if name not in before and '/backups/' not in name], [])

    def test_files_of_others_stay(self) -> None:
        self.write(self.commands[0], '#!/bin/sh\necho another tool\n')
        document = json.loads(self.claude.read_text())
        document['hooks']['SessionStart'][-1]['hooks'].append(OTHER)
        self.write(self.claude, json.dumps(document))
        said = uninstall(self.home, apply=True)
        self.assertIn('another tool', self.commands[0].read_text())
        self.assertFalse(self.commands[1].exists())
        self.assertNotIn(f'  {self.commands[0]}\n', said)
        self.assertEqual(self.hooks_of(self.claude)['SessionStart'], [{'hooks': [OTHER]}])

    def test_settings_that_cannot_be_read_do_not_stop_it(self) -> None:
        self.write(self.settings_path, '{"context_root": ')
        uninstall(self.home, apply=True)
        self.assertEqual([path for path in (self.runtime, *self.commands) if path.exists()], [])

    def test_a_file_it_cannot_edit_stops_it_before_any_change(self) -> None:
        self.write(self.claude, '{')
        before = tree(self.home)
        with self.assertRaisesRegex(Problem, 'settings.json'):
            uninstall(self.home, apply=True)
        self.assertEqual(tree(self.home), before)


if __name__ == '__main__':
    unittest.main()
