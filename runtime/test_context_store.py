"""Settings, projects and saved lines."""

import json
import os
import sqlite3
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from context_store import Problem, Settings, atomic_text, git_store, lock
from test_support import TOKEN, Sandbox, git


class ProjectTests(Sandbox):
    def project_at(self, folder: Path) -> str | None:
        project = Settings(self.settings_path).project_at(folder)
        return project and project.slug

    def test_a_worktree_belongs_to_the_project_and_a_repository_inside_it_does_not(self) -> None:
        git(self.app, 'commit', '--allow-empty', '-qm', 'Start')
        worktree = self.home / 'other worktree'
        git(self.app, 'worktree', 'add', '-q', '--detach', worktree)
        (self.app / 'src').mkdir()
        (worktree / 'src').mkdir()
        nested = self.repository('my-app/nested')
        for folder, slug in ((self.app, 'my-app'), (self.app / 'src', 'my-app'), (worktree, 'my-app'), (worktree / 'src', 'my-app'),
                             (nested, None), (self.home, None), (self.repository('other'), None)):
            with self.subTest(folder=folder):
                self.assertEqual(self.project_at(folder), slug)
        self.assertEqual(git_store(worktree / 'src'), self.app / '.git')
        self.assertIsNone(git_store(self.home))

    def test_the_folder_of_the_notes_belongs_to_the_project(self) -> None:
        self.write(self.notes / 'context.md', 'Notes.')
        self.assertEqual(self.project_at(self.notes), 'my-app')

    def test_the_closest_registered_folder_wins(self) -> None:
        plain = self.home / 'plain'
        (plain / 'inner/deep').mkdir(parents=True)
        self.configure({'slug': 'outer', 'roots': [str(plain)]}, {'slug': 'inner', 'roots': [str(plain / 'inner')]})
        self.assertEqual(self.project_at(plain / 'inner/deep'), 'inner')
        self.assertEqual(self.project_at(plain), 'outer')

    def test_a_registered_folder_that_became_a_link_or_went_away_stops_nothing(self) -> None:
        # Glow Up 0.3 refused every tool call after this.
        moved = self.home / 'moved'
        self.app.rename(moved)
        self.app.symlink_to(moved)
        self.assertEqual(self.project_at(self.app), 'my-app')
        self.assertEqual(self.project_at(moved), 'my-app')
        self.app.unlink()
        self.assertEqual(Settings(self.settings_path).warnings, [])
        self.assertIn('my-app', self.glow_up('project', 'list', cwd=self.home))

    def test_an_entry_that_cannot_be_used_is_left_out_and_named(self) -> None:
        for entry, reason in (({'slug': 'Not A Slug'}, 'lowercase'), ({'slug': 'local'}, 'lowercase'), ({'slug': 'other', 'roots': '/x'}, '`roots`'),
                              ({'slug': 'other', 'context_sources': ['notes.md']}, 'full paths'), ({'slug': 'my-app'}, 'Another project'),
                              ({'slug': 'other', 'context_dir': 'notes'}, '`context_dir`'), ('text', 'lowercase')):
            with self.subTest(entry=entry):
                self.configure(entry)
                settings = Settings(self.settings_path)
                self.assertEqual([project.slug for project in settings.projects], ['my-app'])
                self.assertEqual(len(settings.warnings), 1)
                self.assertIn(reason, settings.warnings[0])
                self.assertIn('To fix:', self.glow_up('status'))

    def test_settings_that_cannot_be_read_say_which_file_and_why(self) -> None:
        for text, reason in (('{', 'cannot be read'), ('[]', 'JSON object'), ('{}', '`context_root`'), ('{"context_root": "context"}', 'full path'),
                             (json.dumps({'context_root': str(self.home)}), 'folder of its own')):
            with self.subTest(text=text):
                self.settings_path.write_text(text)
                with self.assertRaisesRegex(Problem, reason) as caught:
                    Settings(self.settings_path)
                self.assertIn(str(self.settings_path), str(caught.exception))
        self.settings_path.unlink()
        self.assertIn('Run ./install', self.glow_up('status', status=1))

    def test_an_excluded_repository_is_known_by_its_git_folder_or_its_place(self) -> None:
        git(self.app, 'commit', '--allow-empty', '-qm', 'Start')
        worktree = self.home / 'worktree'
        git(self.app, 'worktree', 'add', '-q', '--detach', worktree)
        for listed in (self.app / '.git', self.home):
            self.configure(orchestration_exclusions=[str(listed)])
            self.assertTrue(Settings(self.settings_path).excludes(worktree))
        self.configure()
        self.assertFalse(Settings(self.settings_path).excludes(worktree))


class StoreTests(Sandbox):
    def save(self, key: str = 'style', text: str = 'Keep answers brief.', scope: str = 'personal') -> None:
        self.store.save(scope, key, text, text, 'prompt-1')

    def test_a_line_is_replaced_by_its_key_and_kept_apart_by_its_scope(self) -> None:
        self.save()
        self.save(text='Keep answers very brief.')
        self.save(text='Keep answers long.', scope='my-app')
        self.assertEqual(self.saved('personal'), [('personal', 'style', 'Keep answers very brief.')])
        self.assertEqual(self.saved('my-app'), [('my-app', 'style', 'Keep answers long.')])
        self.assertEqual(len(self.saved()), 2)
        self.assertTrue(self.store.forget('my-app', 'style'))
        self.assertFalse(self.store.forget('my-app', 'style'))
        self.assertEqual(self.saved(), [('personal', 'style', 'Keep answers very brief.')])

    def test_a_saved_line_never_expires_and_an_old_one_does_on_its_day(self) -> None:
        self.save()
        with self.store.connection() as connection:
            item = {'key': 'old', 'kind': 'lesson', 'scope': 'my-app', 'text': 'A lesson.', 'evidence': 'A lesson.', 'updated': 1}
            connection.execute('INSERT INTO memory VALUES (?, ?, 1, ?, ?)', ('old', 'my-app', time.time() + 60, json.dumps(item)))
        self.assertEqual([key for _, key, _ in self.saved()], ['old', 'style'])
        with patch('context_store.time.time', return_value=time.time() + 400 * 86400):
            self.assertEqual([key for _, key, _ in self.saved()], ['style'])

    def test_prompts_are_kept_for_some_days_and_without_credentials(self) -> None:
        with patch('context_store.time.time', return_value=time.time() - 8 * 86400):
            self.store.record_prompt('An old prompt.')
        self.assertEqual(self.store.prompts(), [])
        with patch.dict(os.environ, {'MY_SERVICE_TOKEN': 'plain-words-as-a-secret'}):
            self.store.record_prompt(f'Use {TOKEN} or plain-words-as-a-secret here.')
        [(name, prompt)] = self.store.prompts()
        self.assertEqual(prompt, 'Use [REDACTED] or [REDACTED] here.')
        self.assertTrue(name.startswith('prompt-'))
        with sqlite3.connect(self.store.database) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM capture').fetchone(), (1,))
        self.assertNotIn(b'An old prompt.', self.store.database.read_bytes())
        self.configure(capture_days=30)
        with patch('context_store.time.time', return_value=time.time() + 20 * 86400):
            self.assertEqual(len(self.store.prompts()), 1)

    def test_a_mark_is_taken_once(self) -> None:
        self.store.mark('rest:session-1')
        self.assertTrue(self.store.take_mark('rest:session-1'))
        self.assertFalse(self.store.take_mark('rest:session-1'))
        with patch('context_store.time.time', return_value=time.time() - 30 * 86400):
            for key in ('rest:old', 'seen:claude'):
                self.store.mark(key)
        self.store.mark('rest:new')
        self.assertEqual((self.store.marked('rest:old'), bool(self.store.marked('seen:claude'))), (0, True))

    def test_a_store_that_cannot_be_written_says_so(self) -> None:
        self.save()
        self.store.database.chmod(0o400)
        self.addCleanup(self.store.database.chmod, 0o600)
        if os.access(self.store.database, os.W_OK):
            self.skipTest('This account writes the file all the same.')
        with self.assertRaisesRegex(Problem, 'cannot be used.*sandbox'):
            self.save(text='Another line.')


class FileTests(Sandbox):
    def test_a_file_is_replaced_whole_and_is_private(self) -> None:
        path = self.write(self.home / 'file.txt', 'old')
        atomic_text(path, 'new')
        self.assertEqual((path.read_text(), path.stat().st_mode & 0o777), ('new', 0o600))
        with patch('context_store.os.replace', side_effect=OSError('The disk is full.')), self.assertRaises(OSError):
            atomic_text(path, 'newer')
        self.assertEqual([item.name for item in path.parent.iterdir() if item.name.startswith('.file')], [])
        self.assertEqual(path.read_text(), 'new')
        link = self.home / 'link.txt'
        link.symlink_to(path)
        atomic_text(link, 'through the link')
        self.assertTrue(link.is_symlink())
        self.assertEqual(path.read_text(), 'through the link')

    def test_a_lock_has_one_holder(self) -> None:
        path = self.home / 'job.lock'
        with lock(path):
            with self.assertRaises(BlockingIOError), lock(path, blocking=False):
                self.fail('Two holders.')
        with lock(path, shared=True), lock(path, shared=True, blocking=False):
            pass
        path.unlink()
        path.symlink_to(self.write(self.home / 'elsewhere', ''))
        with self.assertRaises(OSError), lock(path):
            self.fail('A link was opened.')


if __name__ == '__main__':
    unittest.main()
