"""What a session starts with."""

import json
import os
import time
import unittest
from pathlib import Path

from commands import LONGEST
from context_store import ROOM, Settings
from session_text import BACKGROUND, LESSONS, OLDER, OPINION_WANTED, PART, STATED, parts, share
from test_support import TOKEN, Sandbox, git


class SessionTextTests(Sandbox):
    def save(self, key: str, text: str, scope: str = 'my-app') -> None:
        self.store.save(scope, key, text, text, 'prompt-1')

    def parts(self, folder: Path | None = None) -> tuple[str, str]:
        return parts(Settings(self.settings_path), self.store, folder or self.app, '/bin/glow-up')

    def test_every_saved_line_reaches_the_session(self) -> None:
        # Glow Up 0.3 loaded 12 lines and said nothing of the others.
        for number in range(40):
            self.save(f'rule-{number}', f'Standing rule number {number:02d} of this project.', 'personal' if number % 4 == 0 else 'my-app')
        text = self.starts_with()
        for number in range(40):
            self.assertEqual(text.count(f'- Standing rule number {number:02d} of this project. [rule-{number}]'), 1)

    def test_what_the_user_said_comes_first_and_notes_follow_as_background(self) -> None:
        self.save('short-replies', 'Keep replies under 40 words.', 'personal')
        self.save('queue', 'We decided to keep one worker queue.')
        self.write(self.notes / 'decisions.md', '# Decisions\n\nExports run nightly.\n')
        text, rest = self.parts()
        self.assertEqual(rest, '')
        order = [text.index(part) for part in ('/bin/glow-up remember', STATED, 'Keep replies under 40 words.', 'keep one worker queue', BACKGROUND, 'Exports run nightly.')]
        self.assertEqual(order, sorted(order))
        self.assertIn(f'Source: {self.notes / "decisions.md"} (modified {time.strftime("%Y-%m-%d")})', text)
        self.assertIn(str(self.context), text)

    def test_nothing_saved_leaves_only_how_to_save(self) -> None:
        text, rest = self.parts()
        self.assertIn('/bin/glow-up remember "<their line, exactly as they typed it>"', text)
        for part in (STATED, OLDER, LESSONS, BACKGROUND, OPINION_WANTED):
            self.assertNotIn(part, text + rest)

    def test_a_full_store_and_long_notes_fit_in_two_parts_with_the_newest_lines_first(self) -> None:
        size = 180
        count = ROOM // (size + 15)
        for number in range(count):
            self.save(f'rule-{number}', f'Rule {number:03d} ' + 'x' * (size - 9))
        for name in ('context', 'brief', 'playbook', 'decisions', 'inbox'):
            self.write(self.notes / f'{name}.md', f'Start of {name}.\n' + f'More of {name}.\n' * 900 + f'End of {name}.\n')
        first, rest = self.parts()
        # Claude Code puts a longer text in a file.
        self.assertLessEqual(max(len(first), len(rest)), PART)
        # A compacted session gets the first part alone.
        self.assertIn(f'Rule {count - 1:03d}', first)
        self.assertNotIn('Rule 000', first)
        self.assertIn('remember', first)
        for number in range(count):
            self.assertEqual((first + rest).count(f'Rule {number:03d}'), 1)
        for name in ('context', 'brief', 'playbook', 'decisions'):
            self.assertIn(f'Start of {name}.', rest)
        self.assertIn('End of inbox.', rest)
        self.assertEqual(rest.count('[Cut here. The rest is in the file.]'), 5)

    def test_whatever_can_be_saved_reaches_the_session(self) -> None:
        # The longest lines leave the most room unused at the end of a part.
        for size in (LONGEST, 700, 90):
            with self.subTest(size=size):
                self.configure()
                self.store.database.unlink(missing_ok=True)
                self.write(self.notes / 'context.md', 'A note. ' * 2000)
                number = 0
                with self.assertRaisesRegex(AssertionError, 'have reached'):
                    while True:
                        number += 1
                        line = f'Rule number {number}: '.ljust(size, 'x')
                        self.types(line)
                        self.glow_up('remember', line, '--key', f'{"long-" * 14}key-{number}')
                context = self.starts_with()
                self.assertEqual([other for other in range(1, number) if f'Rule number {other}: ' not in context], [])
                self.assertNotIn('did not fit', context)

    def test_lines_that_cannot_fit_are_counted(self) -> None:
        # A store of an earlier release can hold more than a session has room for.
        for number in range(200):
            self.save(f'rule-{number}', f'Rule {number:03d} ' + 'x' * 171)
        first, rest = self.parts()
        self.assertLessEqual(max(len(first), len(rest)), PART)
        kept = sum(f'Rule {number:03d}' in first + rest for number in range(200))
        self.assertIn(f'{200 - kept} older saved lines did not fit. /bin/glow-up status shows them all.', rest)

    def test_lessons_of_earlier_releases_stand_apart(self) -> None:
        self.save('flaky', 'The upload test is flaky on slow disks.')
        with self.store.connection() as connection:
            [payload] = connection.execute("SELECT payload FROM memory WHERE key='flaky'").fetchone()
            connection.execute("UPDATE memory SET payload=? WHERE key='flaky'", (json.dumps({**json.loads(payload), 'kind': 'lesson'}),))
        text, _ = self.parts()
        self.assertNotIn(STATED, text)
        self.assertLess(text.index(LESSONS), text.index('The upload test is flaky'))

    def test_other_projects_and_repositories_get_none_of_it(self) -> None:
        other = self.repository('other')
        source, elsewhere = self.write(self.home / 'first.md', 'The first digest.\n'), self.write(self.home / 'second.md', 'The second digest.\n')
        self.configure({'slug': 'other', 'roots': [str(other)], 'context_sources': [str(elsewhere)]}, project={'context_sources': [str(source)]})
        self.save('rule', 'A rule of my app.')
        self.save('style', 'A rule for everything.', 'personal')
        self.write(self.notes / 'brief.md', 'The brief of my app.')
        nested = self.repository('my-app/nested')
        git(self.app, 'commit', '--allow-empty', '-qm', 'Start')
        worktree = self.home / 'worktree'
        git(self.app, 'worktree', 'add', '-q', '--detach', worktree)
        mine = ('A rule of my app.', 'The brief of my app.', 'The first digest.')
        for folder, there in ((self.app, mine), (worktree, mine), (other, ('The second digest.',)), (nested, ()), (self.home, ())):
            text = self.parts(folder)[0]
            with self.subTest(folder=folder):
                self.assertIn('A rule for everything.', text)
                for part in (*mine, 'The second digest.'):
                    self.assertEqual(part in text, part in there)

    def test_a_project_can_keep_its_notes_in_another_folder(self) -> None:
        self.configure(project={'context_dir': str(self.context)})
        self.write(self.context / 'brief.md', 'The digest at the top.')
        self.assertIn('The digest at the top.', self.parts()[0])
        self.assertFalse((self.context / 'workspaces').exists())

    def test_an_excluded_repository_gets_only_what_is_personal(self) -> None:
        self.configure(orchestration_exclusions=[str(self.app / '.git')])
        self.save('rule', 'A rule of my app.')
        self.save('style', 'A rule for everything.', 'personal')
        self.write(self.context / 'local/personal.md', 'I write in the morning.')
        text = '\n'.join(self.parts())
        self.assertIn('A rule for everything.', text)
        self.assertIn('I write in the morning.', text)
        self.assertNotIn('A rule of my app.', text)
        self.assertNotIn('remember', text)

    def test_a_project_can_ask_for_a_second_opinion_before_hard_decisions(self) -> None:
        self.assertNotIn(OPINION_WANTED, self.parts()[0])
        self.configure(project={'advisers': True})
        self.assertIn(OPINION_WANTED, self.parts()[0])


class NoteTests(Sandbox):
    def text(self) -> str:
        return self.starts_with()

    def test_a_note_that_holds_only_its_heading_is_left_out(self) -> None:
        note = self.write(self.notes / 'decisions.md', '# my-app: decisions\n')
        other = self.write(self.home / 'elsewhere/decisions.md', '# Preserve this instruction\n')
        self.configure(project={'context_sources': [str(other)]})
        self.assertNotIn(str(note), self.text())
        self.assertIn('# Preserve this instruction', self.text())
        note.write_text('# my-app: decisions\nKeep the format stable.\n')
        self.assertIn('Keep the format stable.', self.text())
        note.write_text('# Verify with the release owner\n')
        self.assertIn('Verify with the release owner', self.text())

    def test_a_long_note_is_cut_and_says_so_and_a_short_one_beside_it_is_whole(self) -> None:
        large, small = self.home / 'large.md', self.home / 'small.md'
        self.write(large, 'An old detail.\n' * 2000 + 'The last line.\n')
        self.write(small, 'The brief of today.\n')
        self.configure(project={'context_sources': [str(large), str(small)]})
        text = self.text()
        self.assertIn('The brief of today.', text)
        self.assertNotIn('The last line.', text)
        self.assertEqual(text.count('[Cut here. The rest is in the file.]'), 1)
        self.assertIn(f'Source: {large} ', text)

    def test_every_note_is_named_when_there_is_room_for_none(self) -> None:
        places = [self.write(self.home / f'source-{number:02d}.md', f'Source {number}.\n' * 900) for number in range(40)]
        self.configure(project={'context_sources': [str(place) for place in places]})
        text = self.text()
        for place in places:
            self.assertIn(str(place), text)

    def test_further_notes_are_named_and_not_loaded(self) -> None:
        for name in ('people.md', 'projects/exports.md', 'projects/mailer.md', 'customers/acme.md', 'meetings/2026-01-02-plan.md', 'meetings/2026-03-04-review.md'):
            self.write(self.notes / name, 'Only on request.')
        topics = self.home / 'topics'
        self.write(topics / 'rendering.md', 'Only on request.')
        self.configure(project={'topic_sources': [str(self.write(self.home / 'guide.md', 'Only on request.'))], 'topic_dirs': [str(topics)]})
        text = self.text()
        self.assertNotIn('Only on request.', text)
        for row in ('- people.md', '- projects/ (2): exports, mailer', '- customers/ (1): acme', '- meetings/ (2): 2026-03-04-review, 2026-01-02-plan',
                    f'- {self.home / "guide.md"}', f'- {topics / "rendering.md"}'):
            self.assertIn(row, text)

    def test_a_note_that_is_not_there_or_leads_outside_is_named_and_stops_nothing(self) -> None:
        # Glow Up 0.3 refused every tool call when it met such a link.
        secret = self.write(self.home / 'secret.md', 'Not a note of this project.')
        self.write(self.notes / 'context.md', 'The context.')
        (self.notes / 'brief.md').symlink_to(secret)
        (self.notes / 'playbook.md').symlink_to(self.notes / 'context.md')
        missing, folder = self.home / 'missing.md', self.home / 'folder'
        folder.mkdir()
        self.configure(project={'context_sources': [str(missing), str(folder)]})
        text = self.text()
        self.assertNotIn('Not a note of this project.', text)
        self.assertEqual(text.count('The context.'), 2)
        self.assertIn(f'{self.notes / "brief.md"} is a link out of the private folder, so it is left out.', text)
        for path in (missing, folder):
            self.assertIn(f'The context source {path} is not there.', text)
            self.assertIn(str(path), self.glow_up('status'))

    def test_a_note_that_cannot_be_read_is_named(self) -> None:
        note = self.write(self.notes / 'context.md', 'The context.')
        note.chmod(0)
        self.addCleanup(note.chmod, 0o600)
        if os.access(note, os.R_OK):
            self.skipTest('This account reads the file all the same.')
        self.assertIn(f'{note} cannot be read: Permission denied.', self.text())

    def test_a_note_is_loaded_without_credentials_and_whatever_its_encoding(self) -> None:
        self.write(self.notes / 'context.md', f'The key is {TOKEN} for now.')
        (self.notes / 'brief.md').write_bytes(b'Caf\xe9 at noon.')
        text = self.text()
        self.assertIn('The key is [REDACTED] for now.', text)
        self.assertIn('at noon.', text)

    def test_folders_the_guard_protects_are_not_loaded(self) -> None:
        folder = self.home / 'archive'
        self.write(folder / 'hidden.md', 'Only for the guard.')
        self.configure(project={'privacy_roots': [str(folder)]})
        self.assertNotIn('hidden', self.text())

    def test_loading_and_saving_change_no_note(self) -> None:
        source = self.write(self.home / 'canonical.md', 'The canonical text.\n')
        self.configure(project={'context_sources': [str(source)]})
        before = source.stat()
        self.types('We decided to ship the editor this week.')
        self.glow_up('remember', 'We decided to ship the editor this week.')
        self.text()
        after = source.stat()
        self.assertEqual((source.read_text(), after.st_ino, after.st_mtime_ns), ('The canonical text.\n', before.st_ino, before.st_mtime_ns))
        self.assertEqual(list(self.notes.glob('*.md')), [])


class ShareTests(unittest.TestCase):
    def test_small_texts_get_all_they_need_and_the_others_equal_parts(self) -> None:
        for sizes, room, given in (([10, 1000, 1000], 210, [10, 100, 100]), ([5, 5], 100, [5, 5]), ([50, 50], 0, [0, 0]), ([], 9, [])):
            with self.subTest(sizes=sizes):
                self.assertEqual(share(sizes, room), given)


if __name__ == '__main__':
    unittest.main()
