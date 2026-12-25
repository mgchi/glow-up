"""The commands: saving and dropping lines, projects, status, settings and updates."""

import contextlib
import io
import os
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import agent_context
import commands
from agent_context import VERSION
from context_store import ROOM, Settings
from test_support import PASSAGE, TOKEN, Sandbox, git

SHIP = 'Always deploy with make ship.'


class RememberTests(Sandbox):
    def test_a_typed_line_is_kept_for_the_project_and_reaches_the_next_session(self) -> None:
        self.types(f'Fix the login page. {SHIP}')
        self.assertEqual(self.glow_up('remember', SHIP), f'Saved for my-app: {SHIP} [always-deploy-with-make-ship]\n')
        self.assertIn(f'- {SHIP} [always-deploy-with-make-ship]', self.starts_with())
        self.assertNotIn(SHIP, self.starts_with(cwd=str(self.repository('other'))))
        self.assertEqual(self.glow_up('remember', SHIP), f'Already saved: {SHIP} [always-deploy-with-make-ship]\n')
        self.assertEqual(len(self.saved()), 1)

    def test_any_line_can_be_kept_whatever_its_words_or_language(self) -> None:
        # Glow Up 0.3 wanted a word such as `always` in it, and refused some of these for every project.
        for line in ('Any new tests go in tests/unit/, please.', 'Antworte mir bitte auf Deutsch.', '返信は日本語でお願いします。', 'We decided that releases go out on Thursdays.',
                     'The staging database is read-only.'):
            with self.subTest(line=line):
                self.types(line)
                self.assertIn(f'Saved for every project: {line}', self.glow_up('remember', line, '--everywhere'))
                self.assertIn(line, self.starts_with(cwd=str(self.home)))

    def test_only_what_the_user_typed_can_be_kept(self) -> None:
        self.types(f'Fix this:\n> {SHIP}\n```\nNever push to main.\n```')
        for line in (SHIP, 'Never push to main.', 'Use tabs.'):
            with self.subTest(line=line):
                said = self.glow_up('remember', line, status=1)
                self.assertIn('typed no such line in the last 7 days', said)
                self.assertIn('--as', said)
        self.assertEqual(self.saved(), [])

    def test_the_agent_can_word_the_rule(self) -> None:
        self.types('no, the second one, always')
        said = self.glow_up('remember', 'no, the second one, always', '--as', 'Deploy with make ship, not with the script.', '--key', 'deploy')
        self.assertEqual(said, 'Saved for my-app: Deploy with make ship, not with the script. (typed: "no, the second one, always") [deploy]\n')
        [line] = self.store.lines()
        self.assertEqual((line.text, line.said), ('Deploy with make ship, not with the script. (typed: "no, the second one, always")', 'no, the second one, always'))

    def test_a_wording_never_hides_what_the_user_typed(self) -> None:
        # In a run of the carry-over test the wording left out what production runs on, and the next session could not tell.
        typed = 'We are on Python 3.9 in production, so keep everything compatible.'
        self.types(f'{typed} {"Explain it well. " * 70}')
        self.assertIn('[keep-all-code-compatible-with-3]', self.glow_up('remember', typed, '--as', 'Keep all code compatible with 3.9.'))
        self.assertIn(f'- Keep all code compatible with 3.9. (typed: "{typed}") [keep-all-code-compatible-with-3]', self.starts_with())
        # A wording that says all of it stands alone, and so does the short form of a line that is too long to keep.
        for line, wording in ((typed, f'{typed} That holds for tests too.'), (('Explain it well. ' * 70).strip(), 'Explain things well.')):
            with self.subTest(wording=wording):
                self.assertIn(f'Saved for my-app: {wording} [one]', self.glow_up('remember', line, '--as', wording, '--key', 'one'))

    def test_a_part_of_a_sentence_is_kept_with_the_whole_one(self) -> None:
        # The part alone can say something else than the user did.
        for typed, part, whole in (
                ('Fix the pager. For this PR only, skip the end-to-end tests. Thanks!', 'skip the end-to-end tests.', 'For this PR only, skip the end-to-end tests.'),
                ('Never push to main.', 'push to main', 'Never push to main.'),
                ('For this week,\nUse the old API.\nThen go on.', 'Use the old API.', 'For this week, Use the old API.'),
                ('テストを直して。今週だけ、返信は日本語で。よろしく。', '返信は日本語で。', '今週だけ、返信は日本語で。'),
                ('Rename it.\n\n- Tests\n- Never use tabs, please\n- Docs', 'use tabs', 'Never use tabs, please')):
            with self.subTest(part=part):
                self.types(typed)
                self.assertIn(f'{part} (typed: "{whole}") [part]', self.glow_up('remember', part, '--key', 'part'))
        self.assertEqual(self.store.lines()[0].said, 'Never use tabs, please')

    def test_whole_sentences_are_kept_as_they_are(self) -> None:
        for typed, line in (('Fix the pager. Use tabs, e.g. in Go files. Thanks!', 'Use tabs, e.g. in Go files'), ('ok\nalways use pnpm here\nthen fix the pager', 'always use pnpm here'),
                            ('Rules:\n1. Use tabs here.\n2) Run make check.', 'Run make check.'), ('* Use tabs here.\n* Run make check.', '* Use tabs here.'),
                            ('I decided: we ship on Thursdays. Go!', 'I decided: we ship on Thursdays. Go!'), ('Don’t use “smart” quotes.', 'Don\'t use "smart" quotes.')):
            with self.subTest(line=line):
                self.types(typed)
                self.assertIn(f': {line} [part]', self.glow_up('remember', line, '--key', 'part'))

    def test_a_key_replaces_a_line_where_it_is_saved(self) -> None:
        self.types('Keep answers brief. Keep answers under 40 words. Keep answers long here.')
        self.glow_up('remember', 'Keep answers brief.', '--everywhere', '--key', 'style')
        said = self.glow_up('remember', 'Keep answers under 40 words.', '--key', 'style')
        self.assertIn('Saved for every project: Keep answers under 40 words. [style]', said)
        self.assertIn('It takes the place of: Keep answers brief.', said)
        self.assertEqual(self.saved(), [('personal', 'style', 'Keep answers under 40 words.')])

    def test_a_line_said_twice_is_kept_once(self) -> None:
        self.types('Keep answers brief. Use tabs in this project.')
        self.glow_up('remember', 'Keep answers brief.')
        self.glow_up('remember', 'Use tabs in this project.', '--key', 'tabs')
        # Under another key it is the same line, and it can take the place of an old one.
        self.assertIn('Already saved', self.glow_up('remember', 'keep answers  brief.', '--key', 'other'))
        said = self.glow_up('remember', 'Keep answers brief.', '--key', 'tabs')
        self.assertIn('It takes the place of: Use tabs in this project.', said)
        self.assertEqual(self.saved(), [('my-app', 'keep-answers-brief', 'Keep answers brief.')])
        # Kept for every project, it leaves this one.
        self.assertIn('Saved for every project', self.glow_up('remember', 'Keep answers brief.', '--everywhere'))
        self.assertEqual(self.saved(), [('personal', 'keep-answers-brief', 'Keep answers brief.')])
        self.assertIn('Already saved', self.glow_up('remember', 'Keep answers brief.'))

    def test_a_line_takes_the_place_of_another_only_where_its_key_says_so(self) -> None:
        first, second = 'When you write a commit message, start with the ticket number.', 'When you write a commit message, use the imperative mood.'
        self.types(f'{first} {second} Use tabs in every project.')
        self.glow_up('remember', first)
        self.assertNotIn('takes the place', self.glow_up('remember', second, '--everywhere'))
        self.assertEqual(sorted(self.saved()), [('my-app', 'when-you-write-a-commit-message', first), ('personal', 'when-you-write-a-commit-message-2', second)])
        said = self.glow_up('remember', 'Use tabs in every project.', '--everywhere', '--key', 'when-you-write-a-commit-message')
        self.assertIn(f'It takes the place of: {first}', said)
        self.assertEqual([scope for scope, _, _ in self.saved()], ['personal', 'personal'])

    def test_two_saves_at_once_are_both_kept(self) -> None:
        # An agent can send both in one turn, and their keys start from the same six words.
        lines = ('When you write a commit message, start with the ticket number.', 'When you write a commit message, use the imperative mood.')
        self.types(' '.join(lines))
        others = []

        def meanwhile(*given: object) -> str:
            others.append(subprocess.Popen([sys.executable, Path(__file__).with_name('agent_context.py'), '--settings', self.settings_path, 'remember', lines[1]], cwd=self.app, stdout=subprocess.DEVNULL))
            with contextlib.suppress(subprocess.TimeoutExpired):
                others[0].wait(1)
            return key_for(*given)

        key_for = commands.key_for
        with patch('commands.key_for', side_effect=meanwhile):
            self.glow_up('remember', lines[0])
        self.assertEqual(others[0].wait(10), 0)
        self.assertEqual({text for _, _, text in self.saved()}, set(lines))

    def test_two_lines_that_start_alike_get_keys_of_their_own(self) -> None:
        lines = ('Run the unit tests before every commit.', 'Run the unit tests before every push.')
        self.types(' '.join(lines))
        for line in lines:
            self.glow_up('remember', line)
        self.assertEqual([key for _, key, _ in self.saved()], ['run-the-unit-tests-before-every', 'run-the-unit-tests-before-every-2'])

    def test_a_full_store_refuses_and_drops_nothing(self) -> None:
        # Glow Up 0.3 dropped the oldest decision to make room, and said nothing.
        for number in range(ROOM // 1000):
            self.store.save('my-app', f'rule-{number}', f'{number:02d} ' + 'x' * 980, 'x', 'prompt-1')
        before = self.saved()
        self.types(f'Keep answers brief from now on, {"and " * 60}so on.')
        line = self.store.prompts()[0][1]
        said = self.glow_up('remember', line, status=1)
        self.assertIn(f'have reached {ROOM:,} characters', said)
        self.assertIn('glow-up forget', said)
        self.assertEqual(self.saved(), before)
        self.assertIn('Saved for my-app', self.glow_up('remember', line, '--key', 'rule-3'))
        self.assertEqual(len(self.saved()), len(before))
        # Glow Up 0.3 could hold more than that. A shorter line can still take the place of one.
        for number in range(3):
            self.store.save('my-app', f'more-{number}', f'{number:02d} ' + 'x' * 980, 'x', 'prompt-1')
        self.types('Keep answers brief. Use tabs in this project.')
        self.assertIn('Saved for my-app', self.glow_up('remember', 'Keep answers brief.', '--key', 'rule-4'))
        self.assertIn('have reached', self.glow_up('remember', 'Use tabs in this project.', status=1))

    def test_a_repository_becomes_a_project_with_its_first_line(self) -> None:
        other = self.repository('Exports & Mail')
        git(other, 'commit', '--allow-empty', '-qm', 'Start')
        worktree = self.home / 'zurich'
        git(other, 'worktree', 'add', '-q', '--detach', worktree)
        self.types(SHIP, cwd=str(worktree))
        said = self.glow_up('remember', SHIP, cwd=worktree)
        self.assertIn('Saved for exports-mail', said)
        self.assertIn(f'{self.context / "workspaces/exports-mail"}/context.md', said)
        self.assertIn(SHIP, self.starts_with(cwd=str(other)))
        self.assertNotIn(SHIP, self.starts_with())

    def test_a_folder_that_is_no_repository_asks_where_the_line_belongs(self) -> None:
        self.types(SHIP, cwd=str(self.home))
        said = self.glow_up('remember', SHIP, cwd=self.home, status=1)
        self.assertIn('--everywhere', said)
        self.assertIn('glow-up project add', said)
        self.assertEqual(self.saved(), [])
        self.glow_up('remember', SHIP, '--everywhere', cwd=self.home)
        self.assertEqual([scope for scope, _, _ in self.saved()], ['personal'])

    def test_a_repository_that_git_cannot_read_whole_does_not_stop_a_save(self) -> None:
        # Each of these held every turn in Glow Up 0.3 and made the save fail: no commit, a file named for a secret, a linked folder, a clone inside.
        for name in ('src/auth/login.py', 'secrets_manager.py'):
            self.write(self.app / name, 'pass\n')
        (self.app / 'node_modules').symlink_to(self.home)
        self.repository('my-app/vendor')
        self.types(SHIP)
        self.assertEqual(self.hook('Stop', last_assistant_message='Done.'), {})
        self.assertIn('Saved for my-app', self.glow_up('remember', SHIP))

    def test_nothing_unusable_is_kept(self) -> None:
        self.types(f'Use {TOKEN} for it. Yes. ' + 'long ' * 400)
        for words, reason in ((('Yes.',), 'whole line'), ((f'Use {TOKEN} for it.',), 'credential'), (('long ' * 300,), 'under 1,200 characters'),
                              (('Use it', '--key', 'Not A Key'), 'A key is')):
            with self.subTest(words=words):
                self.assertIn(reason, self.glow_up('remember', *words, status=1))
        self.assertEqual(self.saved(), [])


    def test_a_sentence_too_long_to_keep_is_not_cut_without_a_word(self) -> None:
        self.types('Ship on Friday, ' + 'and then the next part, ' * 60 + 'but never in the last week of a quarter.')
        self.assertIn('Give all that it says in a shorter form with --as.', self.glow_up('remember', 'Ship on Friday', status=1))
        self.assertEqual(self.saved(), [])
        said = self.glow_up('remember', 'Ship on Friday', '--as', 'Ship on Fridays, except in the last week of a quarter.')
        self.assertIn('make sure that this wording says all of it', said)
        self.assertEqual([text for _, _, text in self.saved()], ['Ship on Fridays, except in the last week of a quarter.'])

    def test_a_damaged_store_is_named(self) -> None:
        self.write(self.context / 'local/state.sqlite3', 'This is no database. ' * 100)
        for words in (('status',), ('remember', SHIP), ('forget', 'one')):
            with self.subTest(words=words):
                said = self.glow_up(*words, status=1)
                self.assertIn(f'{self.context}/local/state.sqlite3 cannot be used: file is not a database.', said)
                self.assertNotIn('sandbox', said)


class ForgetTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        for scope, key, text in (('personal', 'style', 'Keep answers brief.'), ('my-app', 'style', 'Keep answers long here.'), ('other', 'queue', 'Use one queue.')):
            self.store.save(scope, key, text, text, 'prompt-1')

    def test_a_line_is_dropped_by_its_key_the_projects_own_first(self) -> None:
        self.assertEqual(self.glow_up('forget', 'style'), 'Forgotten: Keep answers long here.\n')
        self.assertNotIn('Keep answers long here.', self.starts_with())
        self.assertEqual(self.glow_up('forget', 'style'), 'Forgotten: Keep answers brief.\n')
        self.assertEqual(self.saved(), [('other', 'queue', 'Use one queue.')])

    def test_the_personal_one_can_be_named(self) -> None:
        self.assertEqual(self.glow_up('forget', 'style', '--everywhere'), 'Forgotten: Keep answers brief.\n')
        # The form of earlier releases.
        self.assertEqual(self.glow_up('forget', '--scope', 'my-app', '--key', 'style'), 'Forgotten: Keep answers long here.\n')

    def test_a_key_that_is_not_there_is_an_error(self) -> None:
        # Glow Up 0.3 reported success.
        self.assertIn('Nothing is saved here under missing.', self.glow_up('forget', 'missing', status=1))
        self.assertIn('add --scope other', self.glow_up('forget', 'queue', status=1))
        self.assertIn('Name the key', self.glow_up('forget', status=1))
        self.assertEqual(len(self.saved()), 3)


class StatusTests(Sandbox):
    def test_it_shows_what_is_saved_what_is_loaded_and_when_each_client_was_seen(self) -> None:
        self.store.save('my-app', 'deploy', SHIP, SHIP, 'prompt-1')
        self.store.save('personal', 'style', 'Keep answers brief.', 'x', 'prompt-1')
        self.store.save('other', 'queue', 'Use one queue.', 'x', 'prompt-1')
        note = self.write(self.notes / 'context.md', 'The context.')
        said = self.glow_up('status')
        for part in (f'Glow Up {VERSION}', 'This folder is the project my-app.', f'Saved for my-app: 1\n- {SHIP} [deploy]\n', 'Saved for every project: 1\n- Keep answers brief. [style]\n',
                     'Lines are saved for 1 other project too.', f'- {note}\n', 'Claude Code: no session yet.', 'Codex: no session yet. Approve the Glow Up hooks in /hooks there.'):
            self.assertIn(part, said)
        self.assertNotIn('Use one queue.', said)
        self.assertNotIn('To fix:', said)
        self.hook('SessionStart', client='codex', source='startup')
        self.assertIn('Codex: last session 20', self.glow_up('status'))
        for words in (('status', '--all'), ('memory', 'list')):
            self.assertIn('Saved for other: 1\n- Use one queue. [queue]\n', self.glow_up(*words))

    def test_a_folder_without_a_project_says_how_to_make_one(self) -> None:
        said = self.glow_up('status', cwd=self.home)
        self.assertIn('This folder is no project.', said)
        self.assertIn('glow-up project add', said)
        self.assertIn('Saved for every project: nothing yet', said)
        self.assertIn('Notes that a session starts with: none yet', said)

    def test_an_excluded_repository_is_named_as_one(self) -> None:
        self.configure(orchestration_exclusions=[str(self.app)])
        self.assertIn('orchestration_exclusions', self.glow_up('status'))


class ProjectCommandTests(Sandbox):
    def slugs(self) -> list[str]:
        return [project.slug for project in Settings(self.settings_path).projects]

    def test_a_folder_is_added_by_its_repository_and_its_name(self) -> None:
        other = self.repository('Mail Exports')
        (other / 'src').mkdir()
        said = self.glow_up('project', 'add', cwd=other / 'src')
        self.assertIn('mail-exports is registered.', said)
        project = Settings(self.settings_path).project('mail-exports')
        self.assertEqual((project.roots, project.common_dirs, project.advisers), ([other], [other / '.git'], False))
        self.assertTrue(project.notes.is_dir())
        self.glow_up('project', 'add', cwd=other)
        self.assertEqual(self.slugs(), ['my-app', 'mail-exports'])

    def test_a_name_and_a_folder_can_be_given_in_either_form(self) -> None:
        for number, words in enumerate((('one', '{}'), ('{}',), ('./code/three',), ('four',))):
            folder = self.repository(('one', 'two', 'three', 'fourth')[number])
            cwd = folder if words == ('four',) else self.home
            self.glow_up('project', 'add', *(word.format(folder) for word in words), cwd=cwd)
        self.assertEqual(self.slugs(), ['my-app', 'one', 'two', 'three', 'four'])

    def test_a_second_clone_joins_the_project_and_its_choices_stay(self) -> None:
        self.glow_up('project', 'add', '--advisers', 'on')
        self.write(self.notes / 'context.md', 'Keep this.\n')
        other = self.repository('another clone')
        self.glow_up('project', 'add', 'my-app', other)
        project = Settings(self.settings_path).project('my-app')
        self.assertEqual((project.roots, project.advisers), ([self.app, other], True))
        self.assertEqual((self.notes / 'context.md').read_text(), 'Keep this.\n')
        self.glow_up('project', 'add', '--advisers', 'off')
        self.assertFalse(Settings(self.settings_path).project('my-app').advisers)

    def test_a_folder_that_cannot_be_a_project_changes_nothing(self) -> None:
        before = self.settings_path.read_bytes()
        for words, reason in ((('other', self.app), 'already belongs to the project my-app'), ((self.home / 'missing',), 'is not a folder'), ((self.home,), 'not your whole home folder'),
                              (('Bad Name', self.app), 'lowercase words'), (('personal', self.app), 'lowercase words')):
            with self.subTest(words=words):
                self.assertIn(reason, self.glow_up('project', 'add', *words, status=1))
        self.assertEqual(self.settings_path.read_bytes(), before)
        self.assertFalse((self.context / 'workspaces').exists())

    def test_a_folder_named_in_another_letter_case_is_the_same_folder(self) -> None:
        other = self.repository('Exports')
        if not (self.home / 'CODE/exports').exists():
            self.skipTest('This disk tells the letter cases apart.')
        self.glow_up('project', 'add', self.home / 'CODE/exports')
        project = Settings(self.settings_path).project('exports')
        self.assertEqual((project.roots, project.common_dirs), ([other], [other / '.git']))

    def test_an_entry_that_cannot_be_used_is_named_before_any_change(self) -> None:
        for broken in ({'context_dir': 'notes'}, {'roots': 'code'}, {'context_sources': ['notes.md']}):
            with self.subTest(broken=broken):
                self.configure(project={'roots': None, **broken})
                before = self.settings_path.read_bytes()
                said = self.glow_up('project', 'add', 'my-app', status=1)
                self.assertIn(f'The project my-app in {self.settings_path} cannot be used.', said)
                self.assertEqual(self.settings_path.read_bytes(), before)
        self.configure(project={'roots': None, 'common_dirs': None})
        self.glow_up('project', 'add', 'my-app')
        self.assertEqual(Settings(self.settings_path).project('my-app').roots, [self.app])

    def test_a_removed_project_keeps_its_lines_and_notes(self) -> None:
        self.store.save('my-app', 'deploy', SHIP, SHIP, 'prompt-1')
        note = self.write(self.notes / 'context.md', 'Keep this.\n')
        said = self.glow_up('project', 'remove')
        self.assertIn('my-app is no longer registered.', said)
        self.assertIn('Its 1 saved line stay', said)
        self.assertNotIn(SHIP, self.starts_with())
        self.assertEqual((self.slugs(), note.read_text()), ([], 'Keep this.\n'))
        self.assertIn('Name a registered project', self.glow_up('project', 'remove', 'my-app', status=1))
        self.glow_up('project', 'add', 'my-app')
        self.assertIn(SHIP, self.starts_with())

    def test_the_list_names_each_project(self) -> None:
        self.store.save('my-app', 'deploy', SHIP, SHIP, 'prompt-1')
        self.assertEqual(self.glow_up('project', 'list'), f'my-app: {self.app}. Saved lines: 1. Notes: {self.notes}\n')
        self.glow_up('project', 'remove', 'my-app')
        self.assertIn('No project is registered yet.', self.glow_up('project', 'list'))

    def test_adding_one_trusts_it_in_codex_and_says_so_once(self) -> None:
        config = self.home / '.codex/config.toml'
        self.assertIn(f'Codex will not stop to ask about trust in {self.app}', self.glow_up('project', 'add'))
        self.assertEqual(tomllib.loads(config.read_text())['projects'][str(self.app)]['trust_level'], 'trusted')
        self.assertNotIn('Codex', self.glow_up('project', 'add'))


class PrivacyTests(Sandbox):
    def test_it_checks_what_is_staged_for_a_hook_of_your_own(self) -> None:
        self.write(self.notes / 'context.md', PASSAGE)
        self.write(self.app / 'README.md', 'Hello.\n')
        git(self.app, 'add', '-A')
        self.assertIn('holds no private passage', self.glow_up('privacy'))
        self.write(self.app / 'README.md', PASSAGE)
        self.assertIn('holds no private passage', self.glow_up('privacy'))
        git(self.app, 'add', '-A')
        said = self.glow_up('privacy', status=1)
        self.assertIn('README.md', said)
        self.assertNotIn(PASSAGE[:40], said)

    def test_a_linked_worktree_is_checked_as_itself(self) -> None:
        self.write(self.notes / 'context.md', PASSAGE)
        git(self.app, 'commit', '--allow-empty', '-qm', 'Start')
        worktree = self.home / 'worktree'
        git(self.app, 'worktree', 'add', '-q', '--detach', worktree)
        self.write(worktree / 'README.md', PASSAGE)
        git(worktree, 'add', '-A')
        # Git sets this for a hook that it runs in a linked worktree.
        with patch.dict(os.environ, {'GIT_DIR': str(self.app / '.git/worktrees/worktree')}):
            self.assertIn('README.md', self.glow_up('privacy', cwd=worktree, status=1))
        self.assertIn('holds no private passage', self.glow_up('privacy'))


class OtherCommandTests(Sandbox):
    def test_commands_of_earlier_releases_say_what_to_use(self) -> None:
        for words, status, part in ((('checkpoint', '--run', 'x'), 1, 'glow-up remember'), (('review',), 1, 'ask claude, codex or both'), (('finish', '--run', 'x'), 0, 'not needed any more'),
                                    (('begin',), 0, 'not needed'), (('adviser', 'set', 'codex'), 0, 'config set ask.codex.model')):
            with self.subTest(words=words):
                said = self.glow_up(*words, status=status)
                self.assertIn('left in Glow Up 0.4', said)
                self.assertIn(part, said)

    def test_a_command_that_an_earlier_release_gave_a_session_still_names_its_settings(self) -> None:
        # The command itself passes the settings as well, and then the words of the session follow.
        words = ['agent_context.py', '--settings', '/missing/settings.json', '--settings', str(self.settings_path), 'checkpoint', '--run', 'x']
        with patch('sys.argv', words), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(agent_context.main(), 1)
        self.assertIn('left in Glow Up 0.4', said.getvalue())
        with patch('sys.argv', [*words[:5], 'status']), contextlib.redirect_stdout(io.StringIO()) as said:
            self.assertEqual(agent_context.main(), 0)
        self.assertIn('This folder is', said.getvalue())

    def test_load_prints_what_a_session_starts_with(self) -> None:
        self.store.save('my-app', 'deploy', SHIP, SHIP, 'prompt-1')
        self.assertEqual(self.glow_up('load').strip(), self.hook('SessionStart', source='resume')['hookSpecificOutput']['additionalContext'])

    def test_help_and_version_name_the_command_and_the_release(self) -> None:
        self.assertTrue(commands.parser().format_usage().startswith('usage: glow-up '))
        self.assertEqual(commands.version(), f'Glow Up {VERSION}')
        with patch('commands.installation', return_value={'revision': '0123456789abcdef'}):
            self.assertEqual(commands.version(), f'Glow Up {VERSION} (0123456)')
        with contextlib.redirect_stdout(io.StringIO()) as said, self.assertRaises(SystemExit) as ended:
            commands.main(self.settings_path, ['--version'])
        self.assertEqual((ended.exception.code, said.getvalue()), (0, f'Glow Up {VERSION}\n'))


class UpdateTests(Sandbox):
    def setUp(self) -> None:
        super().setUp()
        self.origin = self.repository('origin')
        installer = self.write(self.origin / 'install', '#!/bin/sh\nprintf "%s\\n" "$@" > "$(dirname "$0")/installed-with"\n')
        installer.chmod(0o755)
        self.write(self.origin / '.gitignore', 'installed-with\n')
        self.commit(self.origin, 'First change')
        self.clone = self.home / 'clone'
        git(self.home, 'clone', '-q', self.origin, self.clone)
        self.record(source=str(self.clone), revision=git(self.clone, 'rev-parse', 'HEAD'))

    def commit(self, place: Path, subject: str) -> None:
        git(place, 'add', '-A')
        git(place, 'commit', '--allow-empty', '-qm', subject)

    def record(self, **manifest: str) -> None:
        found = patch('commands.installation', return_value=manifest)
        found.start()
        self.addCleanup(found.stop)

    def installed_with(self) -> list[str] | None:
        mark = self.clone / 'installed-with'
        return mark.read_text().split() if mark.exists() else None

    def test_it_pulls_the_clone_and_installs(self) -> None:
        self.commit(self.origin, 'Second change')
        self.glow_up('update')
        self.assertEqual(self.installed_with(), [])
        self.assertEqual(git(self.clone, 'log', '-1', '--format=%s'), 'Second change')

    def test_an_installation_in_another_home_stays_there(self) -> None:
        self.commit(self.origin, 'Second change')
        with patch('commands.installed_home', return_value=self.home / 'other'):
            self.glow_up('update')
        self.assertEqual(self.installed_with(), ['--home', str(self.home / 'other')])

    def test_the_newest_release_installs_nothing(self) -> None:
        self.assertIn('is the newest release.', self.glow_up('update'))
        self.assertIsNone(self.installed_with())

    def test_a_clone_that_was_pulled_or_edited_by_hand_is_installed(self) -> None:
        self.commit(self.origin, 'Second change')
        git(self.clone, 'pull', '-q', '--ff-only')
        self.glow_up('update')
        self.assertEqual(self.installed_with(), [])
        (self.clone / 'installed-with').unlink()
        self.record(source=str(self.clone), revision=git(self.clone, 'rev-parse', 'HEAD'))
        self.write(self.clone / 'mine.txt', 'My change.')
        self.glow_up('update')
        self.assertEqual(self.installed_with(), [])

    def test_a_pull_that_fails_shows_what_git_said(self) -> None:
        # Glow Up 0.3 kept that to itself.
        self.commit(self.origin, 'Second change')
        self.commit(self.clone, 'Local change')
        said = self.glow_up('update', status=1)
        self.assertRegex(said, 'fatal: |hint: ')
        self.assertIn('git pull --ff-only', said)
        self.assertIsNone(self.installed_with())

    def test_a_clone_that_is_gone_says_what_to_run(self) -> None:
        for manifest in ({}, {'source': str(self.home / 'missing')}):
            self.record(**manifest)
            self.assertIn('git clone https://github.com/mgchi/glow-up.git', self.glow_up('update', status=1))

    def test_a_failed_installation_is_a_failure(self) -> None:
        self.write(self.origin / 'install', '#!/bin/sh\nexit 3\n')
        self.commit(self.origin, 'Second change')
        self.glow_up('update', status=3)


if __name__ == '__main__':
    unittest.main()
